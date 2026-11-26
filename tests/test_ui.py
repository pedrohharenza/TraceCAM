"""Headless desktop workflow tests; optional when the UI extra is absent."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication
    from tracecam.ui import MainWindow, DEFAULTS, painter_path, prepare
    UI_AVAILABLE = True
except ImportError:
    UI_AVAILABLE = False

from tracecam.cli import export_isolation

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(UI_AVAILABLE, 'install .[ui] for desktop tests')
class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.config = json.loads(json.dumps({'machine': DEFAULTS['machine'], 'isolation': DEFAULTS['isolation']}))
        self.config['isolation']['contour_count'] = 1
        self.window.apply_config(self.config)
        self.source = ROOT / 'tests/fixtures/copper-simple.gbr'
        self.window.source.setText(str(self.source))

    def tearDown(self):
        self.wait()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def wait(self):
        deadline = time.monotonic() + 30
        while self.window.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.app.processEvents()
        self.assertFalse(self.window.busy, 'background operation timed out')

    def test_ui_cli_exports_match(self):
        result = prepare(self.source, self.config, 'isolation')
        self.assertTrue(result['ready'])
        with tempfile.TemporaryDirectory() as folder:
            config_path = Path(folder) / 'config.json'
            config_path.write_text(json.dumps(self.config))
            output = Path(folder) / 'job'
            export_isolation(self.source, config_path, output)
            for name, value in result['artifacts'].items():
                self.assertEqual((output / name).read_text(encoding='utf-8'), value)

    def test_background_generation_and_stale_export(self):
        self.window.start_generation('isolation')
        self.assertTrue(self.window.busy)
        self.assertFalse(self.window.export_button.isEnabled())
        self.wait()
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertIn('Copper', self.window.view.layers)
        self.window.checks['Copper'].setChecked(False)
        self.assertFalse(self.window.view.layers['Copper'].isVisible())
        self.window.fields['isolation', 'feed'].setText('700')
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.export_button.isEnabled())

    def test_changed_settings_discard_worker_result(self):
        self.window.start_generation('isolation')
        self.window.fields['isolation', 'contour_count'].setText('3')
        self.wait()
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.export_button.isEnabled())

    def test_invalid_settings_and_failed_generation(self):
        self.window.fields['isolation', 'contour_count'].setText('1.5')
        self.window.start_generation('isolation')
        self.assertFalse(self.window.busy)
        self.assertIn('whole number', self.window.summary.text())
        self.window.apply_config(self.config)
        self.window.fields['isolation', 'board_width'].setText('1')
        self.window.start_generation('isolation')
        self.wait()
        self.assertIn('board bounds', self.window.summary.text())
        self.assertFalse(self.window.export_button.isEnabled())

    def test_holes_and_orientation(self):
        from shapely.geometry import box
        path = painter_path(box(1, 1, 10, 10).difference(box(3, 3, 5, 5)))
        self.assertTrue(path.contains(QPointF(2, -2)))
        self.assertFalse(path.contains(QPointF(4, -4)))
        self.assertFalse(path.contains(QPointF(2, 2)))

    def test_arbitrary_layer_and_zero_width_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'outline.gko'
            path.write_text('%TF.FileFunction,Profile,NP*%\n%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0*%\nD10*\nX0Y0D02*\nX10000000Y0D01*\nM02*\n', encoding='utf-8')
            for gpu in (False, True):
                result = prepare(path, self.config, 'preview', gpu=gpu)
                self.assertIn('Profile, NP', result['summary'])
                self.assertIn('Outlines', result['layers'])
                self.assertGreater(result['layers']['Outlines'].elementCount(), 1)
                self.assertNotIn('gpu_error', result)
            with self.assertRaisesRegex(ValueError, 'zero-width'):
                prepare(path, self.config, 'isolation')

    def test_connected_exposure_paths_do_not_bridge_travel(self):
        from tracecam.core import Machine, MotionJob, Travel, Expose
        from tracecam.ui import motion_paths
        job = MotionJob(Machine(**self.config['machine']), (
            Travel(1, 1), Expose(2, 1, 600, 200), Expose(2, 2, 600, 200),
            Travel(5, 5), Expose(6, 5, 600, 200)), 1)
        exposure, travel = motion_paths(job)
        self.assertEqual(exposure.elementCount(), 5)
        self.assertTrue(exposure.elementAt(0).isMoveTo())
        self.assertTrue(exposure.elementAt(3).isMoveTo())
        self.assertEqual([(exposure.elementAt(i).x, exposure.elementAt(i).y) for i in range(5)],
                         [(1, -1), (2, -1), (2, -2), (5, -5), (6, -5)])
        self.assertEqual(travel.elementCount(), 2)

    def test_tiled_render_matches_original_at_multiple_scales(self):
        import numpy as np
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QGraphicsScene
        from shapely.geometry import box, Point
        from shapely.ops import unary_union
        from tracecam.ui import FootprintLayer, footprint_tiles, COLORS
        geometry = box(0, 0, 10, 10).difference(Point(5, 5).buffer(2, quad_segs=600))
        geometry = geometry.difference(box(0, 4.95, 10, 5.05))
        # Dense holes in one corner force unequal neighboring quadtree cells.
        geometry = geometry.difference(unary_union([Point(x, y).buffer(.2, quad_segs=128)
                                                     for x in (1, 2, 3) for y in (1, 2, 3)]))
        path = painter_path(geometry)
        tiles = footprint_tiles(geometry, path)
        self.assertGreater(len(tiles), 1)
        for dpr in (1, 1.25, 2):
            for extent in (6, 12, 200):
                images = []
                for tiled in (False, True):
                    from PySide6.QtGui import QColor, QPen
                    scene = QGraphicsScene()
                    if tiled:
                        scene.addItem(FootprintLayer(path, tiles))
                    else:
                        item = scene.addPath(path, QPen(Qt.PenStyle.NoPen))
                        item.setBrush(QColor(COLORS['Burn footprint']))
                    image = QImage(int(600*dpr), int(600*dpr), QImage.Format.Format_ARGB32)
                    image.setDevicePixelRatio(dpr)
                    image.fill(Qt.GlobalColor.white)
                    painter = QPainter(image)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    scene.render(painter, QRectF(0, 0, 600, 600), QRectF(-1.003, -11.007, extent, extent))
                    painter.end()
                    images.append(np.frombuffer(image.bits(), dtype=np.uint8).copy().astype(int))
                delta = np.abs(images[0]-images[1])
                with self.subTest(dpr=dpr, extent=extent):
                    # Clipped tile rasterization may differ by a few rounding
                    # levels along true curves, but must not introduce seams.
                    self.assertLessEqual(delta.max(), 4)
                    self.assertLessEqual(np.count_nonzero(delta > 1) / delta.size, .001)

    def test_tile_cache_eviction_and_pixel_alignment(self):
        import numpy as np
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QPainter, QTransform
        from shapely.geometry import Point
        from tracecam.ui import TileImageCache, FootprintLayer, footprint_tiles
        small = QImage(10, 10, QImage.Format.Format_ARGB32_Premultiplied)
        cache = TileImageCache(800)
        cache.put('a', small)
        cache.put('b', small)
        cache.get('a')
        cache.put('c', small)
        self.assertIsNone(cache.get('b'))
        self.assertEqual(cache.bytes, 800)
        cache.put('large', QImage(30, 30, small.format()))
        self.assertEqual(cache.bytes, 800)

        geometry = Point(0, 0).buffer(2, quad_segs=600)
        path = painter_path(geometry)
        layer = FootprintLayer(path, footprint_tiles(geometry, path))
        for scale, offset in ((100, 300.25), (100, 304.25), (100, 304.5), (110, 300.25)):
            images = []
            for budget in (0, 64*1024*1024, 64*1024*1024):
                layer.image_cache.budget = budget
                image = QImage(600, 600, small.format())
                image.fill(Qt.GlobalColor.white)
                painter = QPainter(image)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setWorldTransform(QTransform(scale, 0, 0, scale, offset, offset))
                for tile in layer.childItems():
                    tile.paint(painter, None)
                painter.end()
                images.append(np.frombuffer(image.bits(), dtype=np.uint8).copy().astype(int))
            self.assertLessEqual(np.abs(images[0]-images[1]).max(), 4)
            self.assertTrue(np.array_equal(images[1], images[2]))
        self.assertGreater(layer.image_cache.hits, 0)
        self.assertGreater(layer.image_cache.misses, 0)
        self.assertLessEqual(layer.image_cache.bytes, layer.image_cache.budget)

    def test_adaptive_tiles_are_unequal_bounded_and_preserve_coverage(self):
        from shapely.geometry import box, Point
        from shapely.ops import unary_union
        from tracecam.ui import footprint_tiles
        holes = unary_union([Point(x, y).buffer(.2, quad_segs=128)
                             for x in (1, 2, 3) for y in (1, 2, 3)])
        geometry = box(0, 0, 10, 10).difference(holes)
        before = geometry.wkb
        tiles = footprint_tiles(geometry, painter_path(geometry))
        self.assertGreater(len(set(round(core.width(), 5) for core, _ in tiles)), 1)
        self.assertLessEqual(len(tiles), 256)
        self.assertTrue(tiles.overview_tiles)
        clips = [box(core.left(), -core.bottom(), core.right(), -core.top()) for core, _ in tiles]
        self.assertLess(geometry.difference(unary_union(clips)).area, 1e-10)
        self.assertEqual(before, geometry.wkb)
        repeated = footprint_tiles(geometry, painter_path(geometry))
        self.assertEqual([core for core, _ in tiles], [core for core, _ in repeated])

    def test_tiled_layer_visibility_and_noninteractive_scene(self):
        from tracecam.ui import FootprintLayer
        result = prepare(ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr', self.config, 'isolation')
        self.window.completed(self.window.revision, result, '')
        self.assertFalse(self.window.view.isInteractive())
        layer = self.window.view.layers['Burn footprint']
        self.assertIsInstance(layer, FootprintLayer)
        self.assertGreater(len(layer.childItems()), 1)
        self.window.checks['Burn footprint'].setChecked(False)
        self.assertTrue(all(not tile.isVisible() for tile in layer.childItems()))
        self.window.checks['Burn footprint'].setChecked(True)
        self.assertTrue(all(tile.isVisible() for tile in layer.childItems()))

    def test_wheel_zoom_keeps_current_cursor_position_fixed(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QWheelEvent
        from shapely.geometry import box
        self.window.show()
        self.app.processEvents()
        view = self.window.view
        view.display({'layers': {'Copper': painter_path(box(0, 0, 10, 10))}}, {})
        for zoom in (1, .1, 10):
            view.fit()
            view.scale(zoom, zoom)
            view.expand_pan_area()
            for position, delta in ((QPoint(75, 90), 120), (QPoint(300, 240), 120),
                                    (QPoint(90, 180), -120)):
                before = view.mapToScene(position)
                old_scale = view.transform().m11()
                event = QWheelEvent(QPointF(position), QPointF(view.viewport().mapToGlobal(position)),
                                    QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                # No preceding mouse move: the wheel position must be sufficient.
                self.app.sendEvent(view.viewport(), event)
                after = view.mapFromScene(before)
                self.assertLessEqual((after-position).manhattanLength(), 2)
                self.assertAlmostEqual(view.transform().m11()/old_scale, 1.25 if delta > 0 else .8)

    def test_panning_at_fit_and_zoomed_out_without_scrollbars(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        from shapely.geometry import box
        self.window.show()
        view = self.window.view
        view.display({'layers': {'Copper': painter_path(box(0, 0, 10, 10))}}, {})
        self.app.processEvents()
        for factor in (1, .1, 20):
            view.scale(factor, factor)
            view.expand_pan_area()
            before = view.mapFromScene(5, -5)
            center = view.viewport().rect().center()
            QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=center)
            QTest.mouseMove(view.viewport(), center + QPoint(70, 40))
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=center + QPoint(70, 40))
            self.app.processEvents()
            delta = view.mapFromScene(5, -5) - before
            self.assertAlmostEqual(delta.x(), 70, delta=2)
            self.assertAlmostEqual(delta.y(), 40, delta=2)
            self.assertFalse(view.horizontalScrollBar().isVisible())
            self.assertFalse(view.verticalScrollBar().isVisible())
            self.assertGreaterEqual(view.grid_spacing() * view.transform().m11(), 35)

    def test_blocked_job_has_diagnostics_and_navigation(self):
        config = self.config
        config['machine']['laser_spot_x'] = .2
        config['machine']['laser_spot_y'] = .1
        result = prepare(ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr', config, 'isolation')
        self.window.completed(self.window.revision, result, '')
        self.assertFalse(self.window.export_button.isEnabled())
        self.assertTrue(self.window.diagnostics_button.isEnabled())
        self.assertNotIn('isolation.gcode', result['artifacts'])
        self.assertTrue(result['regions'])
        self.window.issues.setCurrentRow(len(result['issues']))
        self.assertTrue(self.window.view.layers['Problems'].isVisible())

    def test_calibration_and_preview_modes(self):
        result = prepare(self.source, self.config, 'preview')
        self.assertFalse(result['ready'])
        self.assertFalse(result['artifacts'])
        calibration = {'machine': DEFAULTS['machine'], 'calibration': DEFAULTS['calibration']}
        self.window.apply_config(calibration)
        self.assertEqual(self.window.mode.currentText(), 'Calibration')
        self.window.start_generation('calibration')
        self.wait()
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertIn('calibration.gcode', self.window.result['artifacts'])

    def test_diagnostic_export_omits_gcode_and_reports_it(self):
        result = prepare(self.source, self.config, 'isolation')
        self.window.completed(self.window.revision, result, '')
        with tempfile.TemporaryDirectory() as folder:
            with patch('tracecam.ui.QFileDialog.getExistingDirectory', return_value=folder), \
                 patch('tracecam.ui.QInputDialog.getText', return_value=('diagnostics', True)):
                self.window.export_result(True)
                self.wait()
            output = Path(folder) / 'diagnostics'
            self.assertFalse((output / 'isolation.gcode').exists())
            self.assertFalse(json.loads((output / 'report.json').read_text())['gcode_exported'])
            self.assertTrue((output / 'isolation.svg').exists())


if __name__ == '__main__':
    unittest.main()
