"""Last-session persistence, including incomplete edits and atomic failures."""
import os
import json
from zipfile import ZipFile, ZIP_DEFLATED
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from tracecam.ui import MainWindow, prepare_workspace
from tracecam.workspace import SourceLayer
from tracecam.session import save_session, restore_session

SOURCE = Path(__file__).parent / 'fixtures/copper-simple.gbr'


class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'state' / 'last-session.tracecam'
        self.window = MainWindow()
        self.restored = MainWindow()
        for window in (self.window, self.restored):
            window.show()
            self.addCleanup(window.close)
        self.app.processEvents()

    def sources(self):
        source = SourceLayer.read(SOURCE)
        self.window.install_sources([source, SourceLayer.read('second.gbr', source.data)])
        self.window.select_source(1)

    def test_embedded_sources_all_settings_order_and_camera(self):
        self.sources()
        self.window.mode.setCurrentText('Inverted clearing')
        self.window.fields['isolation', 'power_x'].setText('123')
        self.window.fields['mask', 'power_y'].setText('145')
        self.window.fields['calibration', 'powers'].setText('50, 150')
        self.window.machine_toggle.setChecked(True)
        key = next(iter(self.window.source_checks))
        self.window.source_checks[key].setChecked(False)
        order = list(reversed(self.window.layer_stack.order()))
        self.window.layer_stack.set_order(order)
        self.window.workspace_splitter.setSizes([380, 600, 280])
        self.window.view.scale(2, 2)
        self.window.view.centerOn(10, -10)
        save_session(self.window, self.path)
        self.assertTrue(restore_session(self.restored, self.path))
        self.assertEqual([s.data for s in self.restored.sources], [s.data for s in self.window.sources])
        self.assertEqual(self.restored.mode.currentText(), 'Inverted clearing')
        self.assertEqual(self.restored.selected_sources['inverted'], 1)
        self.assertEqual(self.restored.layer_stack.order(), order)
        self.assertFalse(self.restored.source_checks[key].isChecked())
        self.assertTrue(self.restored.machine_toggle.isChecked())
        for section in ('isolation', 'mask', 'calibration'):
            self.assertEqual(self.restored.config(section), self.window.config(section))
        self.assertEqual(self.restored.view.transform(), self.window.view.transform())
        self.assertEqual(self.restored.workspace_splitter.sizes(), self.window.workspace_splitter.sizes())
        before = self.window.view.mapToScene(self.window.view.viewport().rect().center())
        after = self.restored.view.mapToScene(self.restored.view.viewport().rect().center())
        self.assertAlmostEqual(before.x(), after.x(), delta=1)
        self.assertAlmostEqual(before.y(), after.y(), delta=1)
        self.assertIn(key, self.restored.view.layers)

    def test_empty_session_preserves_unfinished_edits_and_all_modes(self):
        self.window.fields['isolation', 'power_x'].setText('unfinished')
        self.window.fields['calibration', 'powers'].setText('80, 90')
        self.window.mode.setCurrentText('Inverted clearing')
        self.window.fields['mask', 'feed_y'].clear()
        save_session(self.window, self.path)
        restore_session(self.restored, self.path)
        self.assertEqual(self.restored.fields['isolation', 'power_x'].text(), 'unfinished')
        self.assertEqual(self.restored.fields['calibration', 'powers'].text(), '80, 90')
        self.assertEqual(self.restored.fields['mask', 'feed_y'].text(), '')
        self.assertEqual(self.restored.mode.currentText(), 'Inverted clearing')
        self.assertFalse(self.restored.sources)
        self.assertIsNone(self.restored.result)

    def test_generated_clearing_and_footprint_restored_without_generation(self):
        self.sources()
        self.window.mode.setCurrentText('Area clearing')
        result = prepare_workspace(self.window.sources, self.window.source_anchor, 1,
                                   self.window.config(), 'clearing')
        result = result['footprint_factory']()
        self.window.completed(self.window.revision, result, '')
        expected = self.window.result['gcode_factory']()
        save_session(self.window, self.path)
        with patch('tracecam.ui.generate_mask', side_effect=AssertionError('No regeneration')):
            restore_session(self.restored, self.path)
        self.assertEqual(self.restored.result['gcode_factory'](), expected)
        self.assertTrue(self.restored.result['footprint_ready'])

    def test_failed_save_keeps_previous_session_and_bad_load_is_harmless(self):
        save_session(self.window, self.path)
        original = self.path.read_bytes()
        with patch('tracecam.project.os.replace', side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                save_session(self.window, self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.path.write_bytes(b'damaged archive')
        self.restored.session_file = self.path
        self.restored.restore_last_session()
        messages = [self.restored.issues.item(i).text() for i in range(self.restored.issues.count())]
        self.assertTrue(any(message.startswith('Warning: Could not restore previous session:')
                            for message in messages), messages)
        self.assertFalse(self.restored.busy)
        self.assertTrue(self.restored.generate_button.isEnabled())
        # A failed restore must not prevent opening a valid session afterward.
        self.path.write_bytes(original)
        self.assertTrue(restore_session(self.restored, self.path))
        self.restored.session_file = None

    def test_close_saves_and_new_workspace_replaces_session(self):
        self.sources()
        self.window.session_file = self.path
        self.window.close()
        self.assertTrue(self.path.exists())
        self.assertTrue(restore_session(self.restored, self.path))
        self.restored.new_workspace()
        self.assertFalse(self.restored.sources)
        self.assertIsNone(self.restored.result)
        self.restored.session_file = self.path
        self.restored.close()
        self.window.session_file = None
        self.restored.session_file = None
        restore_session(self.window, self.path)
        self.assertFalse(self.window.sources)

    def test_calibration_selected_keeps_other_mode_settings(self):
        self.sources()
        self.window.mode.setCurrentText('Calibration')
        self.window.fields['mask', 'power_x'].setText('77')
        save_session(self.window, self.path)
        restore_session(self.restored, self.path)
        self.assertEqual(self.restored.mode.currentText(), 'Calibration')
        self.assertEqual(self.restored.fields['mask', 'power_x'].text(), '77')
        self.assertEqual(len(self.restored.sources), 2)

    def test_legacy_session_feed_is_migrated_to_both_axes(self):
        save_session(self.window, self.path)
        with ZipFile(self.path) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(entries['project.json'])
        fields = manifest['view']['session']['fields']['isolation']
        fields.pop('feed_x')
        fields.pop('feed_y')
        fields['feed'] = '725'
        entries['project.json'] = json.dumps(manifest).encode()
        with ZipFile(self.path, 'w', ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        restore_session(self.restored, self.path)
        self.assertEqual(self.restored.config()['isolation']['feed_x'], 725)
        self.assertEqual(self.restored.config()['isolation']['feed_y'], 725)

    def test_close_waits_for_completed_result_before_saving(self):
        self.sources()
        self.window.mode.setCurrentText('Area clearing')
        result = prepare_workspace(self.window.sources, self.window.source_anchor, 1,
                                   self.window.config(), 'clearing')
        self.window.session_file = self.path
        self.window.busy = True
        self.window.close()
        self.assertTrue(self.window.closing)
        self.assertFalse(self.path.exists())
        self.window.completed(self.window.revision, result, '')
        self.app.processEvents()
        self.window.session_file = None
        restore_session(self.restored, self.path)
        self.assertEqual(self.restored.result['gcode_factory'](), result['gcode_factory']())
