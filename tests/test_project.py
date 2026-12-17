"""Project persistence preserves manufacturing data and avoids regeneration."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from tracecam.ui import MainWindow, DEFAULTS, prepare
    from tracecam.project import save_project, load_project
    UI_AVAILABLE = True
except ImportError:
    UI_AVAILABLE = False

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(UI_AVAILABLE, 'Install UI dependencies')
class ProjectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.filename = Path(self.directory.name)/'example.tracecam'
        self.source = ROOT/'tests/fixtures/copper-simple.gbr'
        self.config = json.loads(json.dumps({'machine': DEFAULTS['machine'], 'isolation': DEFAULTS['isolation']}))
        self.config['isolation']['contour_count'] = 1
        self.view = dict(transform=[2, 0, 0, 2, 0, 0], center=[8, -10], visible={'Copper': False, 'Exposure': True})

    def generated(self, **kwargs):
        return prepare(self.source, self.config, 'isolation', defer_exports=True, **kwargs)

    def save(self, result):
        return save_project(self.filename, self.config, self.source.name, self.source.read_bytes(), result, self.view)

    def test_roundtrip_paths_gcode_warnings_and_meshes_without_generation(self):
        original = self.generated(gpu=True, defer_footprint=True)
        expected = original['gcode_factory']()
        with patch('tracecam.ui.with_burn_footprint', side_effect=AssertionError('Unexpected footprint calculation')):
            self.save(original)
        with patch('tracecam.ui.build_isolation', side_effect=AssertionError('Unexpected regeneration')), \
             patch('tracecam.ui.load_copper', side_effect=AssertionError('Unexpected import')):
            loaded = load_project(self.filename, gpu=True)
        restored = loaded['result']
        self.assertEqual(restored['gcode_factory'](), expected)
        self.assertEqual(restored['issues'], original['issues'])
        self.assertEqual(restored['regions'], original['regions'])
        self.assertEqual(restored['layers'], original['layers'])
        self.assertEqual(restored['gpu_meshes'], original['gpu_meshes'])
        self.assertEqual(restored['isolation_snapshot'].plan.job, original['isolation_snapshot'].plan.job)
        self.assertEqual(loaded['source_bytes'], self.source.read_bytes())
        self.assertEqual(loaded['view'], self.view)
        self.assertFalse(restored['footprint_ready'])
        self.assertIn('footprint_factory', restored)
        footprint = restored['footprint_factory']()
        self.assertTrue(footprint['footprint_ready'])
        self.assertEqual(footprint['project_source'], self.source.read_bytes())

    def test_calculated_footprint_is_preserved(self):
        original = self.generated(defer_footprint=True)['footprint_factory']()
        self.save(original)
        with patch('tracecam.ui.with_burn_footprint', side_effect=AssertionError('Unexpected recomputation')):
            restored = load_project(self.filename)['result']
        self.assertTrue(restored['footprint_ready'])
        self.assertNotIn('footprint_factory', restored)
        self.assertEqual(restored['isolation_snapshot'].plan.footprint.wkb,
                         original['isolation_snapshot'].plan.footprint.wkb)
        self.assertEqual(restored['gcode_factory'](), original['gcode_factory']())

    def test_failed_save_preserves_existing_archive(self):
        result = self.generated(defer_footprint=True)
        self.save(result)
        previous = self.filename.read_bytes()
        with patch('tracecam.project.path_bytes', side_effect=OSError('Disk failure')):
            with self.assertRaisesRegex(OSError, 'Disk failure'):
                self.save(result)
        self.assertEqual(self.filename.read_bytes(), previous)
        self.assertEqual(list(self.filename.parent.glob('.tracecam-*.tmp')), [])

    def test_corrupt_and_future_archives_are_rejected(self):
        self.filename.write_bytes(b'broken')
        with self.assertRaisesRegex(ValueError, 'Could not open project'):
            load_project(self.filename)
        with ZipFile(self.filename, 'w') as archive:
            archive.writestr('project.json', json.dumps({'format': 'TraceCAM project', 'version': 999}))
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            load_project(self.filename)

    def test_settings_only_and_calibration_projects(self):
        self.save(None)
        self.assertIsNone(load_project(self.filename)['result'])
        self.config = {'machine': DEFAULTS['machine'], 'calibration': DEFAULTS['calibration']}
        original = prepare('', self.config, 'calibration')
        save_project(self.filename, self.config, '', b'', original, self.view)
        restored = load_project(self.filename)['result']
        self.assertEqual(restored['artifacts'], original['artifacts'])
        self.assertEqual(restored['layers'], original['layers'])

    def test_legacy_calibration_restores_metadata_without_changing_motion(self):
        config = {'machine': dict(DEFAULTS['machine']), 'calibration': DEFAULTS['calibration']}
        config['machine'].pop('material')
        result = prepare('', config, 'calibration')
        expected = result['artifacts']['calibration.gcode']
        legacy = expected[expected.index('; TraceCAM calibration - '):]
        result['artifacts']['calibration.gcode'] = legacy
        save_project(self.filename, config, '', b'', result, self.view)
        with patch('tracecam.ui.generate', side_effect=AssertionError('Unexpected regeneration')):
            restored = load_project(self.filename)['result']
        self.assertEqual(restored['artifacts']['calibration.gcode'], expected)
        save_project(self.filename, config, '', b'', restored, self.view)
        self.assertEqual(load_project(self.filename)['result']['artifacts']['calibration.gcode'], expected)

    def test_ui_save_open_restores_embedded_source_view_and_export(self):
        window = MainWindow()
        self.addCleanup(window.close)
        window.apply_config(self.config)
        window.source.setText(str(self.source))
        original = self.generated(defer_footprint=True)
        window.completed(window.revision, original, '')
        window.checks['Copper'].setChecked(False)
        window.view.scale(2, 2)
        transform = window.view.transform()
        def wait():
            deadline = time.monotonic()+15
            while window.busy and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.005)
            self.app.processEvents()
            self.assertFalse(window.busy)
        with patch('tracecam.ui.QFileDialog.getSaveFileName', return_value=(str(self.filename), '')):
            window.save_project()
            wait()
        self.assertTrue(self.filename.exists(), '\n'.join(window.issues.item(i).text() for i in range(window.issues.count())))
        window.fields['isolation', 'contour_count'].setText('2')
        with patch('tracecam.ui.QFileDialog.getOpenFileName', return_value=(str(self.filename), '')):
            window.open_project()
            wait()
        self.assertEqual(window.config(), self.config)
        self.assertIsNotNone(window.result, '\n'.join(window.issues.item(i).text() for i in range(window.issues.count())))
        self.assertTrue(window.export_button.isEnabled())
        self.assertFalse(window.checks['Copper'].isChecked())
        self.assertEqual(window.view.transform(), transform)
        self.assertNotEqual(window.source.text(), str(self.source))
        self.assertEqual(Path(window.source.text()).read_bytes(), self.source.read_bytes())
        self.assertEqual(window.result['gcode_factory'](), original['gcode_factory']())
        # A broken archive must leave the restored project available for export.
        before = window.result
        self.filename.write_bytes(b'bad')
        with patch('tracecam.ui.QFileDialog.getOpenFileName', return_value=(str(self.filename), '')):
            window.open_project()
            wait()
        self.assertIs(window.result, before)
        self.assertTrue(window.export_button.isEnabled())
        if window.project_directory:
            window.project_directory.cleanup()

    def test_blocked_result_remains_blocked(self):
        self.config['isolation']['feed'] = .00001
        self.config['isolation'].update(feed_x=None, feed_y=None)
        original = self.generated(defer_footprint=True)
        self.assertFalse(original['ready'])
        self.save(original)
        restored = load_project(self.filename)['result']
        self.assertFalse(restored['ready'])
        with self.assertRaisesRegex(ValueError, 'blocked'):
            restored['gcode_factory']()
