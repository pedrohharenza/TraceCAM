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

    def test_etching_compensation_updates_cached_paths_and_saved_settings(self):
        from tracecam.ui import IsolationCache
        cache = IsolationCache()
        _, baseline, _ = cache.build(self.source, self.config)
        self.config['isolation']['etching_compensation'] = .02
        self.window.apply_config(self.config)
        self.assertEqual(self.window.config()['isolation']['etching_compensation'], .02)
        _, compensated, _ = cache.build(self.source, self.config)
        self.assertIsNot(baseline.paths, compensated.paths)
        self.assertGreater(compensated.copper.area, baseline.copper.area)
        result = prepare(self.source, self.config, 'isolation', cache=cache)
        saved = json.loads(result['artifacts']['settings.json'])
        self.assertEqual(saved['isolation']['etching_compensation'], .02)
        self.assertEqual(json.loads(result['artifacts']['report.json'])['etching_compensation_mm'], .02)
        self.assertEqual(result['artifacts']['isolation.gcode'],
                         prepare(self.source, saved, 'isolation')['artifacts']['isolation.gcode'])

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

    def test_isolation_progress_and_timings_include_cached_generation(self):
        from tracecam.ui import IsolationCache
        cache = IsolationCache()
        for clock, expected in (([100, 102, 105], (2, 5)), ([200, 201, 201.5], (1, 1.5))):
            updates = []
            with patch('tracecam.ui.perf_counter', side_effect=clock):
                result = prepare(self.source, self.config, 'isolation', cache=cache,
                                 defer_exports=True, on_progress=lambda value, stage: updates.append((value, stage)))
            values = [value for value, _ in updates]
            self.assertEqual(values, sorted(values))
            self.assertEqual(values[0], 0)
            self.assertEqual(values[-1], 100)
            self.assertEqual(result['generation_seconds'], expected[0])
            self.assertEqual(result['preview_seconds'], expected[1])
            summary = self.window.result_summary(result)
            self.assertIn(f'Paths calculated in {expected[0]:.1f} s', summary)
            self.assertIn(f'Full preview ready in {expected[1]:.1f} s', summary)

    def test_progress_message_tracks_worker_without_changing_layout(self):
        self.window.show()
        self.app.processEvents()
        geometry = self.window.workspace_splitter.geometry()
        self.window.start_generation('isolation')
        self.assertTrue(self.window.progress_timer.isActive())
        self.assertIn('0%', self.window.progress_item.text())
        self.window.update_progress(self.window.revision, 40, 'Generating contour 2 of 5')
        self.assertIn('40% • Generating contour 2 of 5', self.window.progress_item.text())
        self.window.centralWidget().layout().activate()
        self.assertEqual(self.window.workspace_splitter.geometry(), geometry)
        self.window.update_progress(self.window.revision-1, 90, 'Outdated')
        self.assertIn('40% • Generating contour 2 of 5', self.window.progress_item.text())
        self.wait()
        self.assertFalse(self.window.progress_timer.isActive())
        self.assertEqual(self.window.workspace_splitter.geometry(), geometry)
        self.assertIsNone(self.window.progress_item)
        self.assertIn('Paths calculated in', '\n'.join(self.window.issues.item(i).text() for i in range(self.window.issues.count())))
        self.assertIn('Path preview ready in', '\n'.join(self.window.issues.item(i).text() for i in range(self.window.issues.count())))
        self.assertIn('Burn footprint not calculated', '\n'.join(self.window.issues.item(i).text() for i in range(self.window.issues.count())))

    def test_messages_preserve_history_use_colors_and_clear(self):
        self.window.clear_messages_button.click()
        colors = []
        for level in ('error', 'warning', 'success', 'info'):
            item = self.window.add_message('Example', level)
            self.assertTrue(item.text().startswith(level.title() + ':'))
            colors.append(item.foreground().color().name())
        self.assertEqual(len(set(colors)), 4)
        self.window.show_error('Failed operation')
        self.assertEqual(self.window.issues.count(), 5)
        self.assertIn('Failed operation', self.window.issues.item(4).text())
        self.window.clear_messages_button.click()
        self.assertEqual(self.window.issues.count(), 0)

    def test_clear_during_progress_allows_further_updates(self):
        self.window.start_generation('isolation')
        self.window.clear_messages_button.click()
        self.assertEqual(self.window.issues.count(), 0)
        self.window.update_progress(self.window.revision, 50, 'Working')
        self.assertEqual(self.window.issues.count(), 1)
        self.assertIn('50%', self.window.progress_item.text())
        self.window.update_progress(self.window.revision, 60, 'Still working')
        self.assertEqual(self.window.issues.count(), 1)

    def test_cached_jobs_match_fresh_exports_and_revalidate_process_settings(self):
        from tracecam.ui import IsolationCache
        cache = IsolationCache()
        for changes in ({}, {'feed': 700}, {'power': 220}, {'passes': 2},
                        {'feed': .00001}, {'feed': 600}, {'contour_count': 2}):
            self.config['isolation'].update(changes)
            cached = prepare(self.source, self.config, 'isolation', cache=cache, defer_exports=True)
            fresh = prepare(self.source, self.config, 'isolation')
            self.assertEqual(cached['issues'], fresh['issues'])
            self.assertEqual(cached['ready'], fresh['ready'])
            self.assertEqual(cached['artifact_factory'](), fresh['artifacts'])
            self.assertFalse(cached['artifacts'])

    def test_cache_reuses_geometry_but_invalidates_artwork_and_spot_changes(self):
        from tracecam import ui
        cache = ui.IsolationCache()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'board.gbr'
            source.write_bytes(self.source.read_bytes())
            with patch('tracecam.ui.build_isolation', wraps=ui.build_isolation) as build:
                prepare(source, self.config, 'isolation', cache=cache, defer_exports=True)
                self.config['isolation']['feed'] = 750
                prepare(source, self.config, 'isolation', cache=cache, defer_exports=True)
                self.assertEqual(build.call_count, 1)
                source.write_bytes(source.read_bytes() + b'\n')
                prepare(source, self.config, 'isolation', cache=cache, defer_exports=True)
                self.assertEqual(build.call_count, 2)
                self.config['machine']['laser_spot_x'] = .03
                prepare(source, self.config, 'isolation', cache=cache, defer_exports=True)
                self.assertEqual(build.call_count, 3)
                self.config['isolation']['path_tolerance'] = 0
                prepare(source, self.config, 'isolation', cache=cache, defer_exports=True)
                self.assertEqual(build.call_count, 4)

    def test_desktop_defers_serialization_until_export_and_keeps_snapshot(self):
        from tracecam import ui
        with patch('tracecam.ui.isolation_artifacts', wraps=ui.isolation_artifacts) as artifacts:
            self.window.start_generation('isolation')
            self.wait()
            artifacts.assert_not_called()
            self.assertTrue(self.window.diagnostics_button.isEnabled())
            snapshot = self.window.result
            self.window.fields['isolation', 'feed_y'].setText('800')
            exported = snapshot['artifact_factory']()
            self.assertEqual(json.loads(exported['settings.json'])['isolation']['feed'], 600)

    def test_background_generation_and_stale_export(self):
        self.window.start_generation('isolation')
        self.assertTrue(self.window.busy)
        self.assertFalse(self.window.export_button.isEnabled())
        self.wait()
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertIn('Copper', self.window.view.layers)
        self.window.checks['Copper'].setChecked(False)
        self.assertFalse(self.window.view.layers['Copper'].isVisible())
        self.window.fields['isolation', 'feed_y'].setText('700')
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.export_button.isEnabled())

    def test_mode_change_does_not_report_changed_settings(self):
        self.window.start_generation('isolation')
        self.wait()
        self.window.clear_messages()
        self.window.mode.setCurrentText('Calibration')
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.export_button.isEnabled())
        self.assertEqual(self.window.issues.count(), 0)

    def test_actual_setting_change_reports_stale_geometry(self):
        self.window.start_generation('isolation')
        self.wait()
        self.window.clear_messages()
        field = self.window.fields['isolation', 'feed_y']
        field.setText(field.text())
        self.assertEqual(self.window.issues.count(), 0)
        field.setText('700')
        self.assertEqual(self.window.issues.count(), 1)
        self.assertIn('displayed geometry is stale', self.window.issues.item(0).text())

    def test_paths_published_before_footprint_preparation(self):
        from tracecam import ui
        for gpu in (False, True):
            snapshots = []
            with patch('tracecam.ui.footprint_tiles', wraps=ui.footprint_tiles) as tiles, \
                 patch('tracecam.ui.isolation_artifacts', wraps=ui.isolation_artifacts) as artifacts:
                def receive(result):
                    self.assertIn('Exposure', result['layers'])
                    self.assertNotIn('Burn footprint', result['layers'])
                    self.assertFalse(result['ready'])
                    self.assertFalse(result['artifacts'])
                    tiles.assert_not_called()
                    artifacts.assert_not_called()
                    if gpu:
                        self.assertIn('Exposure', result['gpu_meshes'])
                        self.assertNotIn('Burn footprint', result['gpu_meshes'])
                    snapshots.append(result)
                final = prepare(self.source, self.config, 'isolation', gpu=gpu, on_paths=receive)
            self.assertEqual(len(snapshots), 1)
            self.assertNotIn('Burn footprint', snapshots[0]['layers'])
            self.assertFalse(snapshots[0]['artifacts'])
            self.assertIn('Burn footprint', final['layers'])
            self.assertTrue(final['ready'])
            if gpu:
                self.assertIn('Burn footprint', final['gpu_meshes'])

    def test_progressive_preview_preserves_view_and_visibility(self):
        from threading import Event
        from tracecam import ui
        release = Event()
        original = ui.footprint_tiles
        def delayed(*args):
            if not release.wait(10):
                raise RuntimeError('test did not release footprint preparation')
            return original(*args)
        self.window.show()
        with patch('tracecam.ui.footprint_tiles', side_effect=delayed):
            self.window.start_generation('isolation')
            self.wait()
            self.assertTrue(self.window.footprint_button.isEnabled())
            self.window.calculate_footprint()
            try:
                self.assertTrue(self.window.busy)
                self.assertIsNotNone(self.window.result)
                self.assertFalse(self.window.export_button.isEnabled())
                self.assertIn('Exposure', self.window.view.layers)
                self.assertNotIn('Burn footprint', self.window.view.layers)
                self.window.checks['Burn footprint'].setChecked(False)
                self.window.checks['Copper'].setChecked(False)
                view = self.window.view
                view.scale(2, 2)
                view.centerOn(12, -14)
                before = view.mapToScene(view.viewport().rect().center())
                zoom = view.transform().m11()
            finally:
                release.set()
                self.wait()
        self.assertIn('Burn footprint', view.layers)
        self.assertFalse(view.layers['Burn footprint'].isVisible())
        self.assertFalse(view.layers['Copper'].isVisible())
        self.assertEqual(view.transform().m11(), zoom)
        after = view.mapToScene(view.viewport().rect().center())
        # Progress visibility and wrapped timing text slightly resize the viewport.
        self.assertLess((after-before).manhattanLength() * zoom, 8)
        self.assertTrue(self.window.export_button.isEnabled())

    def test_desktop_footprint_is_explicit_and_reuses_generated_paths(self):
        from tracecam import isolation, ui
        with patch.object(isolation, '_burn_footprint', wraps=isolation._burn_footprint) as burn, \
                patch.object(ui, 'build_isolation', wraps=ui.build_isolation) as build:
            self.window.start_generation('isolation')
            self.wait()
            burn.assert_not_called()
            self.assertNotIn('Burn footprint', self.window.view.layers)
            self.assertIn('not calculated', self.window.checks['Burn footprint'].text())
            self.assertTrue(self.window.export_button.isEnabled())
            self.assertTrue(self.window.footprint_button.isEnabled())
            self.window.calculate_footprint()
            self.wait()
            self.assertEqual(burn.call_count, 1)
            self.assertEqual(build.call_count, 1)
            self.assertIn('Burn footprint', self.window.view.layers)
            self.assertTrue(self.window.result['footprint_ready'])
            self.assertFalse(self.window.footprint_button.isEnabled())
            self.window.fields['isolation', 'feed_y'].setText('700')
            self.assertFalse(self.window.footprint_button.isEnabled())
            self.window.start_generation('isolation')
            self.wait()
            self.assertEqual(burn.call_count, 1)
            self.assertEqual(build.call_count, 1)
            self.assertTrue(self.window.result['footprint_ready'])
            self.window.fields['machine', 'laser_spot_x'].setText('.03')
            self.window.start_generation('isolation')
            self.wait()
            self.assertEqual(build.call_count, 2)
            self.assertNotIn('Burn footprint', self.window.view.layers)
            self.assertTrue(self.window.footprint_button.isEnabled())

    def test_deferred_export_calculates_footprint_once_from_snapshot(self):
        from tracecam import isolation, ui
        expected = prepare(self.source, self.config, 'isolation')['artifacts']
        for gpu in (False, True):
            with patch.object(isolation, '_burn_footprint', wraps=isolation._burn_footprint) as burn:
                result = prepare(self.source, self.config, 'isolation', defer_exports=True,
                                 defer_footprint=True, gpu=gpu)
                burn.assert_not_called()
                self.assertFalse(result['footprint_ready'])
                self.assertEqual(result['artifact_factory'](), expected)
                self.assertEqual(result['artifact_factory'](), expected)
                self.assertEqual(burn.call_count, 1)
                full = result['footprint_factory']()
                self.assertEqual(burn.call_count, 1)
                self.assertNotIn('Burn footprint', result['layers'])
                self.assertIn('Burn footprint', full['layers'])
                self.assertEqual(full['artifact_factory'](), expected)
                if gpu:
                    self.assertNotIn('gpu_error', full)
                    self.assertIn('Burn footprint', full['gpu_meshes'])

    def test_failed_footprint_can_be_retried_and_stale_result_is_ignored(self):
        from tracecam import isolation
        self.window.start_generation('isolation')
        self.wait()
        original = self.window.result
        with patch.object(isolation, '_burn_footprint', side_effect=ValueError('footprint failed')):
            self.window.calculate_footprint()
            self.wait()
        self.assertIs(self.window.result, original)
        self.assertTrue(self.window.footprint_button.isEnabled())
        self.assertTrue(self.window.export_button.isEnabled())
        self.window.calculate_footprint()
        self.wait()
        full, revision = self.window.result, self.window.revision
        self.window.fields['isolation', 'contour_count'].setText('2')
        self.window.completed(revision, full, '')
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.footprint_button.isEnabled())

    def test_stale_paths_and_closing_window_ignore_partial_preview(self):
        partials = []
        prepare(self.source, self.config, 'isolation', on_paths=partials.append)
        revision = self.window.revision
        self.window.invalidate()
        self.window.paths_ready(revision, partials[0])
        self.assertNotIn('Exposure', self.window.view.layers)
        self.window.closing = True
        self.window.paths_ready(self.window.revision, partials[0])
        self.assertNotIn('Exposure', self.window.view.layers)

    def test_changed_settings_keep_original_worker_result_and_session(self):
        from tracecam.session import save_session, restore_session
        from tracecam.project import load_project
        self.window.start_generation('isolation')
        self.window.fields['isolation', 'contour_count'].setText('3')
        self.wait()
        self.assertIsNotNone(self.window.result)
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertEqual(self.window.result['project_config']['isolation']['contour_count'], 1)
        original = self.window.result['gcode_factory']()
        self.assertEqual(self.window.fields['isolation', 'contour_count'].text(), '3')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session.tracecam'
            save_session(self.window, path)
            restored = MainWindow()
            try:
                self.assertTrue(restore_session(restored, path))
                self.assertEqual(restored.fields['isolation', 'contour_count'].text(), '3')
                self.assertEqual(restored.result['gcode_factory'](), original)
            finally:
                restored.close()
            path = Path(folder) / 'project.tracecam'
            with patch('tracecam.ui.QFileDialog.getSaveFileName', return_value=(str(path), '')):
                self.window.save_project()
            self.wait()
            self.assertEqual(load_project(path)['config']['isolation']['contour_count'], 1)
        self.window.start_generation('isolation')
        self.wait()
        self.assertEqual(self.window.result['project_config']['isolation']['contour_count'], 3)

    def test_source_change_still_discards_worker_result(self):
        self.window.start_generation('isolation')
        self.window.source.setText(str(self.source) + '.changed')
        self.wait()
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.export_button.isEnabled())

    def test_invalid_settings_and_failed_generation(self):
        self.window.fields['isolation', 'contour_count'].setText('1.5')
        self.window.start_generation('isolation')
        self.assertFalse(self.window.busy)
        self.assertIn('whole number', '\n'.join(self.window.issues.item(i).text() for i in range(self.window.issues.count())))
        self.window.apply_config(self.config)
        self.window.fields['isolation', 'board_width'].setText('1')
        self.window.start_generation('isolation')
        self.wait()
        self.assertIn('board bounds', '\n'.join(self.window.issues.item(i).text() for i in range(self.window.issues.count())))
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
        result = prepare(ROOT / 'tests/fixtures/copper-reference.gbr', self.config, 'isolation')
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

    def test_coordinates_follow_hover_and_button_movement(self):
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtGui import QMouseEvent
        self.window.show()
        self.app.processEvents()
        view = self.window.view
        self.assertTrue(view.viewport().hasMouseTracking())
        for index, buttons in enumerate((Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                                        Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton)):
            cursor = view.viewport().rect().center() + QPoint(index * 10, index * 5)
            view.coordinate_text = ''
            event = QMouseEvent(QEvent.Type.MouseMove, QPointF(cursor),
                                QPointF(view.viewport().mapToGlobal(cursor)),
                                Qt.MouseButton.NoButton, buttons, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(view.viewport(), event)
            point = view.mapToScene(cursor)
            self.assertEqual(view.coordinate_text,
                             f'X {point.x():.4f}   Y {-point.y():.4f} mm')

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
            point = view.mapToScene(center + QPoint(70, 40))
            self.assertEqual(view.coordinate_text,
                             f'X {point.x():.4f}   Y {-point.y():.4f} mm')
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=center + QPoint(70, 40))
            self.app.processEvents()
            delta = view.mapFromScene(5, -5) - before
            self.assertAlmostEqual(delta.x(), 70, delta=2)
            self.assertAlmostEqual(delta.y(), 40, delta=2)
            self.assertFalse(view.horizontalScrollBar().isVisible())
            self.assertFalse(view.verticalScrollBar().isVisible())
            self.assertGreaterEqual(view.grid_spacing() * view.transform().m11(), 35)

    def test_warning_job_allows_export_and_preserves_navigation(self):
        config = self.config
        config['machine']['laser_spot_x'] = .2
        config['machine']['laser_spot_y'] = .1
        result = prepare(ROOT / 'tests/fixtures/copper-reference.gbr', config, 'isolation')
        self.window.completed(self.window.revision, result, '')
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertTrue(self.window.diagnostics_button.isEnabled())
        self.assertIn('isolation.gcode', result['artifacts'])
        self.assertIn('isolation.gcode', result['gcode_factory']())
        self.assertTrue(result['warnings'])
        self.assertFalse(result['blocking_issues'])
        self.assertTrue(result['regions'])
        from PySide6.QtCore import Qt
        for row in range(self.window.issues.count()):
            if self.window.issues.item(row).data(Qt.ItemDataRole.UserRole):
                self.window.issues.setCurrentRow(row)
                break
        self.assertTrue(self.window.view.layers['Problems'].isVisible())

    def test_invalid_feed_still_blocks_export_with_boundary_warnings(self):
        config = self.config
        config['machine']['laser_spot_x'] = .2
        config['machine']['laser_spot_y'] = .1
        config['isolation']['feed'] = .00001
        config['isolation'].update(feed_x=None, feed_y=None)
        result = prepare(ROOT / 'tests/fixtures/copper-reference.gbr', config, 'isolation',
                         defer_exports=True, defer_footprint=True)
        self.window.completed(self.window.revision, result, '')
        self.assertFalse(self.window.export_button.isEnabled())
        self.assertTrue(result['warnings'])
        self.assertTrue(result['blocking_issues'])
        self.assertTrue(result['regions'])
        with self.assertRaisesRegex(ValueError, 'Isolation is blocked'):
            result['gcode_factory']()

    def test_calibration_hatch_settings_round_trip(self):
        config = {'machine': DEFAULTS['machine'],
                  'calibration': dict(DEFAULTS['calibration'], hatch_angle=45, alternate_hatch=False,
                                      speeds_x=[300, 600, 900], speeds_y=[400, 700, 1000],
                                      powers_x=[100, 200, 300], powers_y=[150, 250, 350],
                                      horizontal_test_lines=False, vertical_test_lines=True,
                                      burn_labels=True, font_size=2.5, label_gap_y=.2)}
        self.window.apply_config(config)
        self.assertEqual(self.window.config()['calibration']['hatch_angle'], 45)
        self.assertFalse(self.window.fields['calibration', 'alternate_hatch'].isChecked())
        self.assertFalse(self.window.config()['calibration']['alternate_hatch'])
        result = prepare('', self.window.config(), 'calibration')
        saved = json.loads(result['artifacts']['settings.json'])
        self.assertEqual(saved['calibration']['hatch_angle'], 45)
        self.assertFalse(saved['calibration']['alternate_hatch'])
        self.assertFalse(saved['calibration']['horizontal_test_lines'])
        self.assertTrue(saved['calibration']['vertical_test_lines'])
        self.assertTrue(saved['calibration']['burn_labels'])
        self.assertEqual(saved['calibration']['font_size'], 2.5)
        self.assertEqual(saved['calibration']['label_gap_y'], .2)
        self.window.fields['calibration', 'label_gap_y'].clear()
        self.assertIsNone(self.window.config()['calibration']['label_gap_y'])
        self.assertEqual(saved['calibration']['speeds_y'], [400, 700, 1000])
        self.assertEqual(saved['calibration']['powers_x'], [100, 200, 300])
        self.assertTrue(self.window.fields['calibration', 'burn_labels'].isChecked())
        self.assertFalse(self.window.fields['calibration', 'horizontal_test_lines'].isChecked())
        self.assertTrue(self.window.fields['calibration', 'vertical_test_lines'].isChecked())
        self.assertEqual(result['artifacts']['calibration.gcode'],
                         prepare('', saved, 'calibration')['artifacts']['calibration.gcode'])

    def test_legacy_calibration_populates_both_axis_lists(self):
        values = {k: v for k, v in DEFAULTS['calibration'].items()
                  if k not in ('speeds_x', 'speeds_y', 'powers_x', 'powers_y')}
        values.update(speeds=[350, 750], powers=[120, 240])
        self.window.apply_config({'machine': DEFAULTS['machine'], 'calibration': values})
        saved = self.window.config()['calibration']
        for axis in ('x', 'y'):
            self.assertEqual(saved[f'speeds_{axis}'], [350, 750])
            self.assertEqual(saved[f'powers_{axis}'], [120, 240])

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
        numbers = self.window.view.layers['Order numbers']
        self.assertTrue(numbers.isVisible())
        check = self.window.checks['Order numbers']
        check.setChecked(False)
        self.assertFalse(numbers.isVisible())
        self.assertTrue(self.window.export_button.isEnabled())
        check.setChecked(True)
        self.assertTrue(numbers.isVisible())

    def test_diagnostic_export_omits_gcode_and_reports_it(self):
        self.window.start_generation('isolation')
        self.wait()
        self.assertFalse(self.window.result['footprint_ready'])
        with tempfile.TemporaryDirectory() as folder:
            with patch('tracecam.ui.QFileDialog.getExistingDirectory', return_value=folder), \
                 patch('tracecam.ui.QInputDialog.getText', return_value=('diagnostics', True)):
                self.window.export_result(True)
                self.wait()
            output = Path(folder) / 'diagnostics'
            self.assertFalse((output / 'isolation.gcode').exists())
            self.assertFalse(json.loads((output / 'report.json').read_text())['gcode_exported'])
            self.assertTrue((output / 'isolation.svg').exists())

    def test_gcode_export_skips_footprint_and_all_preview_artifacts(self):
        expected = prepare(self.source, self.config, 'isolation')['artifacts']['isolation.gcode']
        with patch('tracecam.isolation._burn_footprint', side_effect=AssertionError('unexpected footprint')), \
                patch('tracecam.ui.isolation_artifacts', side_effect=AssertionError('unexpected SVG artifacts')):
            self.window.start_generation('isolation')
            self.wait()
            snapshot = self.window.result
            self.assertFalse(snapshot['footprint_ready'])
            with tempfile.TemporaryDirectory() as folder:
                with patch('tracecam.ui.QFileDialog.getExistingDirectory', return_value=folder), \
                        patch('tracecam.ui.QInputDialog.getText', return_value=('gcode-only', True)):
                    self.window.export_result(False)
                    self.wait()
                output = Path(folder) / 'gcode-only'
                self.assertEqual({p.name for p in output.iterdir()}, {'isolation.gcode'})
                self.assertEqual((output / 'isolation.gcode').read_text(), expected)
            self.assertFalse(snapshot['footprint_ready'])
            self.assertTrue(self.window.footprint_button.isEnabled())
            self.window.fields['isolation', 'feed_y'].setText('800')
            self.assertEqual(snapshot['gcode_factory'](), {'isolation.gcode': expected})

    def test_calibration_export_writes_only_gcode(self):
        self.window.apply_config({'machine': DEFAULTS['machine'], 'calibration': DEFAULTS['calibration']})
        self.window.fields['machine', 'material'].setText('Coated PCB')
        self.window.start_generation('calibration')
        self.wait()
        expected = self.window.result['artifacts']['calibration.gcode']
        self.assertIn('; MATERIAL: Coated PCB', expected)
        with tempfile.TemporaryDirectory() as folder:
            with patch('tracecam.ui.QFileDialog.getExistingDirectory', return_value=folder), \
                    patch('tracecam.ui.QInputDialog.getText', return_value=('calibration-code', True)):
                self.window.export_result(False)
                self.wait()
            output = Path(folder) / 'calibration-code'
            self.assertEqual({p.name for p in output.iterdir()}, {'calibration.gcode'})
            self.assertEqual((output / 'calibration.gcode').read_text(), expected)


if __name__ == '__main__':
    unittest.main()
