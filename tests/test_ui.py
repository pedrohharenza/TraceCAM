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
