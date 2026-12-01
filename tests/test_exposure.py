"""Exposure colors use generated segment values and never alter machining."""
import os
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QPointF, QSettings, Qt, QTimer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QGraphicsItemGroup, QSpinBox
from tracecam.core import Machine, MotionJob, Travel, Expose
from tracecam.exposure import ExposurePreview, gradient_color
from tracecam.ui import BoardView, MainWindow, DEFAULTS, COLORS, motion_paths, prepare, prepare_workspace
from tracecam.workspace import SourceLayer
from tracecam.project import save_project, load_project
from tracecam.session import save_session, restore_session


class ExposureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.job = MotionJob(Machine(**DEFAULTS['machine']),
            (Travel(1, 1), Expose(4, 1, 100, 300), Travel(1, 3), Expose(4, 3, 200, 50)), 1)
        exposure, travel = motion_paths(self.job)
        self.preview = ExposurePreview.from_job(self.job)
        self.result = dict(layers={'Exposure': exposure, 'Travel': travel}, exposure_preview=self.preview)

    def test_generated_values_and_disconnected_paths(self):
        self.assertEqual(self.preview.value_range('speed'), (100, 200))
        self.assertEqual(self.preview.value_range('power'), (50, 300))
        for mode in ('speed', 'power'):
            groups = self.preview.groups(mode)
            self.assertEqual(len(groups), 2)
            self.assertEqual({color for color, _, _ in groups},
                             {gradient_color(0).name(), gradient_color(1).name()})
            for _, path, _ in groups:
                self.assertEqual(path.elementCount(), 2)
                self.assertEqual(path.elementAt(0).y, path.elementAt(1).y)
            gpu = self.preview.groups(mode, gpu=True)
            self.assertTrue(all(mesh.count > 0 for _, _, mesh in gpu))
        self.assertFalse(self.preview.segments.flags.writeable)

    def test_constant_values_and_empty_preview(self):
        same = replace(self.job, moves=(Travel(1, 1), Expose(2, 1, 600, 100),
                                       Travel(1, 2), Expose(2, 2, 600, 100)))
        preview = ExposurePreview.from_job(same)
        self.assertEqual(len(preview.groups('speed')), 1)
        self.assertEqual(preview.groups('speed')[0][1].elementCount(), 4)
        self.assertIn('600 mm/min (constant)', preview.legend('speed'))
        empty = ExposurePreview.from_job(replace(same, moves=()))
        self.assertEqual(empty.groups('speed'), ())
        self.assertEqual(empty.legend('power'), '')

    def test_default_and_gradient_use_same_gpu_renderer_and_width(self):
        from tracecam.gpu import GPUItem, line_mesh
        view = BoardView()
        try:
            # Test renderer selection and mesh reuse without requiring a native
            # OpenGL context in the headless suite.
            view.gpu_enabled = True
            with patch('tracecam.gpu.line_mesh', wraps=line_mesh) as build:
                default = view.exposure_item(self.result)
                again = view.exposure_item(self.result)
                self.assertIsInstance(default, GPUItem)
                self.assertEqual(default.width, 2)
                self.assertIs(default.mesh, again.mesh)
                self.assertEqual(build.call_count, 1)
                self.assertEqual(default.mesh.count, 2)
            view.exposure_color_mode = 'speed'
            gradient = view.exposure_item(self.result)
            self.assertTrue(all(isinstance(child, GPUItem) and child.width == default.width
                                for child in gradient.childItems()))
            self.assertEqual(sum(child.mesh.count for child in gradient.childItems()), default.mesh.count)
            view.exposure_color_mode = 'default'
            legacy = view.exposure_item({'layers': self.result['layers']})
            self.assertIsInstance(legacy, GPUItem)
            self.assertEqual(legacy.mesh.vertices, default.mesh.vertices)
            view.gpu_enabled = False
            cpu = view.exposure_item(self.result)
            self.assertEqual(cpu.pen().widthF(), default.width)
        finally:
            view.gpu_enabled = False
            view.close()
            view.deleteLater()
            self.app.processEvents()

    def test_menu_colors_pixels_camera_visibility_and_default_restore(self):
        view = BoardView()
        try:
            view.resize(600, 400)
            view.show()
            view.display(self.result, {'Exposure': True, 'Travel': False})
            self.app.processEvents()
            transform = view.transform()
            center = view.mapToScene(view.viewport().rect().center())
            travel = view.layers['Travel']
            menu = view.exposure_menu()
            actions = {a.text(): a for a in menu.actions()}
            self.assertEqual(set(actions), {'Default color', 'Speed gradient color', 'Power gradient color'})
            actions['Speed gradient color'].trigger()
            self.assertEqual(view.exposure_color_mode, 'speed')
            self.assertIsInstance(view.layers['Exposure'], QGraphicsItemGroup)
            self.assertIs(view.layers['Travel'], travel)
            self.assertEqual(view.transform(), transform)
            self.assertEqual(view.mapToScene(view.viewport().rect().center()), center)
            image = QImage(view.viewport().size(), QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.white)
            painter = QPainter(image)
            view.render(painter)
            painter.end()
            for point, color in ((QPointF(2, -1), gradient_color(0)), (QPointF(2, -3), gradient_color(1))):
                pos = view.mapFromScene(point)
                colors = [image.pixelColor(pos.x()+dx, pos.y()+dy) for dx in range(-2, 3) for dy in range(-2, 3)]
                self.assertTrue(any(abs(c.red()-color.red())+abs(c.green()-color.green())+
                                    abs(c.blue()-color.blue()) < 40 for c in colors))
            view.layers['Exposure'].setVisible(False)
            actions['Power gradient color'].trigger()
            self.assertFalse(view.layers['Exposure'].isVisible())
            actions['Default color'].trigger()
            self.assertEqual(view.layers['Exposure'].pen().color().name(), COLORS['Exposure'])
            self.assertFalse(view.layers['Travel'].isVisible())
            self.assertEqual(self.preview.segments.tolist(), ExposurePreview.from_job(self.job).segments.tolist())
            menu.deleteLater()
        finally:
            view.close()
            view.deleteLater()
            self.app.processEvents()

    def test_missing_legacy_values_disable_gradients(self):
        view = BoardView()
        view.display(dict(layers=self.result['layers']), {})
        menu = view.exposure_menu()
        self.assertEqual([a.isEnabled() for a in menu.actions()], [True, False, False])
        menu.deleteLater()
        view.close()
        view.deleteLater()
        self.app.processEvents()

    def test_width_changes_preserve_view_and_apply_to_all_colors(self):
        view = BoardView()
        try:
            view.display(self.result, {'Exposure': False, 'Travel': False})
            transform = view.transform()
            for mode in ('default', 'speed', 'power'):
                view.set_exposure_color_mode(mode)
                old = view.layers['Exposure']
                old.setZValue(7)
                width = view.exposure_line_width + 1
                view.set_exposure_line_width(width)
                item = view.layers['Exposure']
                children = item.childItems() if isinstance(item, QGraphicsItemGroup) else [item]
                self.assertTrue(all(child.pen().widthF() == width for child in children))
                self.assertFalse(item.isVisible())
                self.assertEqual(item.zValue(), 7)
                self.assertEqual(view.transform(), transform)
                self.assertIs(view.last_display[0], self.result)
            for invalid in (0, 51, 2.5):
                with self.assertRaises(ValueError):
                    view.set_exposure_line_width(invalid)
        finally:
            view.close()
            view.deleteLater()

    def test_preferences_apply_cancel_defaults_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            preferences = QSettings(str(Path(directory) / 'preferences.ini'), QSettings.Format.IniFormat)
            window = MainWindow(preferences=preferences)
            failures = []
            def interact():
                try:
                    dialog = window.findChild(QDialog)
                    spin = dialog.findChild(QSpinBox, 'exposureLineWidth')
                    buttons = dialog.findChild(QDialogButtonBox)
                    self.assertEqual(spin.value(), 2)
                    spin.setValue(5)
                    buttons.button(QDialogButtonBox.StandardButton.Apply).click()
                    self.assertEqual(window.view.exposure_line_width, 5)
                    buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).click()
                    self.assertEqual(spin.value(), 2)
                    buttons.button(QDialogButtonBox.StandardButton.Cancel).click()
                except Exception as error:
                    failures.append(error)
                    window.findChild(QDialog).reject()
            try:
                edit = next(a.menu() for a in window.menuBar().actions() if a.text() == '&Edit')
                QTimer.singleShot(0, interact)
                edit.actions()[0].trigger()
                if failures:
                    raise failures[0]
                self.assertEqual(window.view.exposure_line_width, 5)
                restored = MainWindow(preferences=QSettings(preferences.fileName(), QSettings.Format.IniFormat))
                try:
                    self.assertEqual(restored.view.exposure_line_width, 5)
                finally:
                    restored.close()
                    restored.deleteLater()
            finally:
                window.close()
                window.deleteLater()
                self.app.processEvents()
    def test_calibration_project_and_session_keep_colors_and_values(self):
        config = {'machine': DEFAULTS['machine'], 'calibration': {**DEFAULTS['calibration'],
                   'speeds': [100, 200], 'powers': [50, 300], 'square_size': .5, 'hatch_spacing': .1}}
        result = prepare('', config, 'calibration')
        data = result['exposure_preview'].segments.tolist()
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={}, exposure_color_mode='power')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'colors.tracecam'
            save_project(path, config, '', b'', result, view)
            project = load_project(path)
            self.assertEqual(project['result']['exposure_preview'].segments.tolist(), data)
            window, restored = MainWindow(), MainWindow()
            try:
                window.restore_project(project)
                self.assertEqual(window.view.exposure_color_mode, 'power')
                self.assertEqual(window.result['artifacts']['calibration.gcode'], result['artifacts']['calibration.gcode'])
                save_session(window, path)
                self.assertTrue(restore_session(restored, path))
                self.assertEqual(restored.view.exposure_color_mode, 'power')
                self.assertEqual(restored.result['exposure_preview'].segments.tolist(), data)
            finally:
                window.close()
                restored.close()
                window.deleteLater()
                restored.deleteLater()
                self.app.processEvents()

    def test_clearing_uses_adapted_power_and_restores_saved_segment_values(self):
        source = SourceLayer.read(Path(__file__).parent/'fixtures/copper-simple.gbr')
        config = {'machine': DEFAULTS['machine'], 'mask': {**DEFAULTS['mask'],
                  'heat_adaptation': True, 'heat_target': .001, 'heat_min_power': 1}}
        result = prepare_workspace([source], source.artwork.geometry.bounds[:2], 0, config, 'clearing')
        original_gcode = result['gcode_factory']()
        preview = result['exposure_preview']
        self.assertLess(preview.value_range('power')[1], config['mask']['power_x'])
        window = MainWindow()
        try:
            window.view.display(result, {'Exposure': True})
            window.view.set_exposure_color_mode('power')
            self.assertEqual(result['gcode_factory'](), original_gcode)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'adapted.tracecam'
                view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={}, exposure_color_mode='power')
                save_project(path, config, source.name, source.data, result, view)
                restored = load_project(path)['result']
                self.assertEqual(restored['exposure_preview'].segments.tolist(), preview.segments.tolist())
                self.assertEqual(restored['gcode_factory'](), original_gcode)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
