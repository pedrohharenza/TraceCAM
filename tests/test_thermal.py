"""Empirical heat integration, bounded adaptation, preview and persistence."""
import json
import math
import os
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QTableWidget
from shapely.geometry import box
from tracecam.core import Expose, Travel, Machine
from tracecam.workspace import MaskSettings, SourceLayer, generate_mask
from tracecam.thermal import estimate, adapt_opening
from tracecam.ui import DEFAULTS, MainWindow, prepare_workspace
from tracecam.project import save_project, load_project
from tracecam.session import save_session, restore_session


class HeatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.machine = Machine(**DEFAULTS['machine'])
        self.settings = MaskSettings(power_x=100, power_y=200, heat_adaptation=True,
                                     heat_target=.1, heat_min_power=50,
                                     heat_response_time=3, heat_min_travel_feed=60)
        self.opening = box(5, 5, 6, 6)
        self.moves = tuple(m for _ in range(8) for m in (Travel(5, 5, 600), Expose(6, 5, 60, 100)))
        self.moves = (replace(self.moves[0], feed=None), *self.moves[1:])

    def test_analytic_heating_and_programmed_time(self):
        moves = (Travel(5, 5), Expose(6, 5, 60, 100))
        peak, burn, cooling = estimate(moves, 2, 1000, 2)
        self.assertAlmostEqual(peak, .1/2 * 2 * (1-math.exp(-.5)))
        self.assertEqual((burn, cooling), (1, 0))
        self.assertAlmostEqual(estimate(moves, 1, 1000, 2)[0], peak*2)
        self.assertGreater(estimate(moves, 2, 1000, 10)[0], peak)

    def test_cooling_and_repetitions_affect_peak(self):
        slow = tuple(replace(m, feed=60) if isinstance(m, Travel) and m.feed else m for m in self.moves)
        fast_stats = estimate(self.moves, 1, 1000, 3)
        slow_stats = estimate(slow, 1, 1000, 3)
        self.assertLess(slow_stats[0], fast_stats[0])
        self.assertEqual(slow_stats[1], fast_stats[1])
        self.assertGreater(slow_stats[2], fast_stats[2])
        self.assertGreater(fast_stats[0], estimate(self.moves[:2], 1, 1000, 3)[0])
        with self.assertRaisesRegex(ValueError, 'controlled internal travel'):
            estimate((self.moves[0], self.moves[1], Travel(5, 5)), 1, 1000, 3)

    def test_estimate_only_preserves_every_movement(self):
        result, report = adapt_opening(self.moves, 0, self.opening, self.machine,
                                      replace(self.settings, heat_adaptation=False, heat_target=None))
        self.assertEqual(result, self.moves)
        self.assertFalse(report.adapted)
        self.assertIsNone(report.target_met)
        self.assertEqual(report.peak_before, report.peak_after)

    def test_negative_gerber_position_has_actionable_error(self):
        _, report = adapt_opening(self.moves, 0, self.opening, self.machine,
                                  replace(self.settings, heat_adaptation=False))
        with self.assertRaisesRegex(ValueError, 'Gerber.*negative position.*positive X/Y.*Artwork origin X'):
            replace(report, bounds=(-1, -2, 3, 4))
        self.assertEqual(replace(report, bounds=(0, 0, 3, 4)).bounds, (0, 0, 3, 4))
        source, _ = self.source_and_config()
        for x, y in ((-1, 5), (5, -1), (-1, -1)):
            artwork = replace(source.artwork, geometry=box(x, y, x+2, y+2))
            with self.subTest(x=x, y=y), self.assertRaisesRegex(
                    ValueError, 'Gerber.*negative position.*positive X/Y.*Artwork origin X'):
                generate_mask(artwork, self.machine, MaskSettings(), inverted=False, include_footprint=False)
        for bounds in ((float('nan'), 0, 1, 1), (0, 0, float('inf'), 1),
                       (False, 0, 1, 1), (1, 0, 0, 1), (0, 1, 1, 1)):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                replace(report, bounds=bounds)
        # Report coordinates do not authorize negative machine movements.
        from tracecam.core import MotionJob, validate_moves
        with self.assertRaises(ValueError):
            validate_moves(MotionJob(self.machine, (Travel(-1, 5), Expose(6, 5, 60, 100)), 1))

    def test_power_first_preserves_directional_ratio_and_burn_feed(self):
        moves = (Travel(5, 5), Expose(6, 5, 60, 100), Travel(6, 5, 600), Expose(6, 6, 60, 200))
        target = estimate(moves, 1, 1000, 3)[0] * .75
        result, report = adapt_opening(moves, 0, self.opening, self.machine,
                                      replace(self.settings, heat_target=target))
        self.assertTrue(report.target_met)
        self.assertAlmostEqual(report.peak_after, target, delta=1e-6)
        self.assertEqual(report.travel_feed, 600)
        self.assertEqual([(m.x, m.y, m.feed) for m in moves], [(m.x, m.y, m.feed) for m in result])
        self.assertAlmostEqual(result[3].power/result[1].power, 2, delta=1e-5)

    def test_cooling_second_respects_power_and_speed_floors(self):
        floor = tuple(replace(m, power=50) if isinstance(m, Expose) else m for m in self.moves)
        slow = tuple(replace(m, feed=60) if isinstance(m, Travel) and m.feed else m for m in floor)
        target = (estimate(floor, 1, 1000, 3)[0] + estimate(slow, 1, 1000, 3)[0])/2
        result, report = adapt_opening(self.moves, 0, self.opening, self.machine,
                                      replace(self.settings, heat_target=target))
        self.assertTrue(report.target_met)
        self.assertTrue(60 <= report.travel_feed < 600)
        self.assertEqual(report.power_min, 50)
        self.assertEqual(report.power_max, 50)
        self.assertIsNone(result[0].feed)
        self.assertTrue(all(m.feed == 60 for m in result if isinstance(m, Expose)))

    def test_unreachable_target_is_reported_without_crossing_limits(self):
        result, report = adapt_opening(self.moves, 0, self.opening, self.machine,
                                      replace(self.settings, heat_target=1e-8))
        self.assertFalse(report.target_met)
        self.assertEqual(report.travel_feed, 60)
        self.assertEqual(report.power_min, 50)
        self.assertGreater(report.peak_after, report.target)
        self.assertTrue(all(m.power >= 50 for m in result if isinstance(m, Expose)))
        rounded_settings = replace(self.settings, heat_target=1e-8,
                                   heat_min_power=50.00001, heat_min_travel_feed=60.00001)
        result, report = adapt_opening(self.moves, 0, self.opening, self.machine, rounded_settings)
        self.assertEqual(report.power_min, 50.0001)
        self.assertEqual(report.travel_feed, 60.0001)

    def test_heat_settings_require_explicit_calibration_inputs(self):
        for changes in (dict(heat_target=None), dict(heat_min_power=None), dict(heat_min_power=101),
                        dict(heat_min_travel_feed=601), dict(heat_response_time=0),
                        dict(heat_target=float('nan')), dict(heat_min_power=-1),
                        dict(heat_adaptation=1), dict(heat_min_travel_feed=.000001)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.settings, **changes)
        self.assertFalse(MaskSettings().heat_adaptation)
        self.assertIsNone(MaskSettings().heat_target)

    def source_and_config(self, adapt=False):
        source = SourceLayer.read(Path(__file__).parent / 'fixtures/copper-simple.gbr')
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .1, 'laser_spot_y': .1},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1, 'heat_adaptation': adapt,
                           'heat_target': .00001, 'heat_min_power': 50}}
        return source, config

    def test_generation_reports_original_area_and_does_not_change_geometry(self):
        source, config = self.source_and_config()
        geometry = box(5, 5, 7, 7).difference(box(5.5, 5.5, 6, 6)).union(box(9, 5, 10, 6))
        artwork = replace(source.artwork, geometry=geometry)
        baseline, openings, _, _ = generate_mask(artwork, self.machine, MaskSettings(**config['mask']),
                                                inverted=False, include_footprint=False)
        adapted, _, _, warnings = generate_mask(artwork, self.machine,
                                               replace(MaskSettings(**config['mask']), heat_adaptation=True),
                                               inverted=False, include_footprint=False)
        self.assertEqual([(type(m), m.x, m.y) for m in baseline.moves],
                         [(type(m), m.x, m.y) for m in adapted.moves])
        self.assertEqual(len(adapted.heat_reports), 2)
        for report in adapted.heat_reports:
            self.assertEqual(report.area, openings.geoms[report.opening_index].area)
            self.assertLessEqual(report.peak_after, report.peak_before)
        self.assertTrue(any('estimated heating remains above target' in w for w in warnings))
        self.assertEqual(sum(isinstance(m, Travel) and m.feed is None for m in adapted.moves), 2)

    def test_project_roundtrip_retains_adapted_moves_reports_and_layers(self):
        source, config = self.source_and_config(True)
        result = prepare_workspace([source], source.artwork.geometry.bounds[:2], 0, config, 'clearing')
        self.assertTrue(any(name.startswith('Heat:') for name in result['layers']))
        self.assertNotIn('Burn footprint', result['layers'])
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'heat.tracecam'
            save_project(path, config, source.name, source.data, result, view)
            with patch('tracecam.ui.generate_mask', side_effect=AssertionError('no regeneration')):
                restored = load_project(path)['result']
            self.assertEqual(restored['clearing_snapshot'].job, result['clearing_snapshot'].job)
            self.assertEqual(restored['gcode_factory'](), result['gcode_factory']())
            self.assertEqual(set(restored['layers']), set(result['layers']))
            report = json.loads(restored['artifact_factory']()['report.json'])
            self.assertEqual(report['heating']['model'], 'opening-heat-index-v1')
            self.assertTrue(report['heating']['openings'])

    def test_legacy_saved_paths_open_without_inventing_heat_estimates(self):
        source, config = self.source_and_config(False)
        result = prepare_workspace([source], source.artwork.geometry.bounds[:2], 0, config, 'clearing')
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'legacy.tracecam'
            save_project(path, config, source.name, source.data, result, view)
            with ZipFile(path) as archive:
                entries = {name: archive.read(name) for name in archive.namelist()}
            manifest = json.loads(entries['project.json'])
            manifest['clearing'].pop('heat_model')
            manifest['clearing'].pop('heat_reports')
            manifest['config']['mask'] = {k: v for k, v in config['mask'].items() if not k.startswith('heat_')}
            layers = [(name, entries[f'layers/{i}.path']) for i, name in enumerate(manifest['layers'])
                      if not name.startswith('Heat:')]
            manifest['layers'] = [name for name, _ in layers]
            for i, (_, data) in enumerate(layers):
                entries[f'layers/{i}.path'] = data
            entries['project.json'] = json.dumps(manifest).encode()
            with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
                for name, data in entries.items():
                    archive.writestr(name, data)
            with patch('tracecam.ui.generate_mask', side_effect=AssertionError('no regeneration')):
                restored = load_project(path)['result']
            self.assertFalse(restored['clearing_snapshot'].job.heat_reports)
            self.assertEqual(restored['gcode_factory'](), result['gcode_factory']())

    def test_inverted_clearing_and_generated_session_retain_adaptation(self):
        source, config = self.source_and_config(True)
        boundary = box(4, 4, 10, 10)
        openings = box(5, 5, 6, 6).union(box(7, 7, 9, 9))
        artwork = replace(source.artwork, geometry=boundary.difference(openings))
        job, areas, _, _ = generate_mask(artwork, self.machine, MaskSettings(**config['mask']),
                                         boundary, inverted=True, include_footprint=False)
        self.assertTrue(areas.equals(openings))
        self.assertEqual(len(job.heat_reports), 2)
        self.assertTrue(all(r.adapted for r in job.heat_reports))
        window, restored = MainWindow(), MainWindow()
        try:
            window.install_sources([source])
            window.apply_config(config)
            result = prepare_workspace(window.sources, window.source_anchor, 0, window.config(), 'clearing')
            window.completed(window.revision, result, '')
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)/'heat-session.tracecam'
                save_session(window, path)
                with patch('tracecam.ui.generate_mask', side_effect=AssertionError('no regeneration')):
                    restore_session(restored, path)
                self.assertEqual(restored.result['clearing_snapshot'].job, result['clearing_snapshot'].job)
                self.assertTrue(restored.config()['mask']['heat_adaptation'])
            window.new_workspace()
            self.assertTrue(all(not check.isChecked() for name, check in window.checks.items()
                                if name.startswith('Heat:')))
        finally:
            window.close()
            restored.close()
            window.deleteLater()
            restored.deleteLater()
            self.app.processEvents()

    def test_ui_estimates_select_opening_and_session_retains_settings(self):
        source, config = self.source_and_config()
        window, restored = MainWindow(), MainWindow()
        try:
            window.install_sources([source])
            window.apply_config(config)
            result = prepare_workspace([source], source.artwork.geometry.bounds[:2], 0, window.config(), 'clearing')
            window.completed(window.revision, result, '')
            self.assertTrue(window.heat_button.isEnabled())
            window.show_heating_estimates()
            table = window.heat_dialog.findChild(QTableWidget)
            self.assertEqual(table.rowCount(), len(result['clearing_snapshot'].job.heat_reports))
            with patch.object(window.view, 'focus_bounds') as focus:
                table.setCurrentCell(0, 0)
                focus.assert_called()
            window.fields['mask', 'heat_response_time'].setText('2.5')
            self.assertFalse(window.heat_button.isEnabled())
            self.assertFalse(window.heat_dialog.isVisible())
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)/'session.tracecam'
                save_session(window, path)
                restore_session(restored, path)
                self.assertEqual(restored.config()['mask']['heat_response_time'], 2.5)
                self.assertFalse(restored.config()['mask']['heat_adaptation'])
            legacy = {**config, 'mask': {k: v for k, v in config['mask'].items() if not k.startswith('heat_')}}
            window.apply_config(legacy)
            self.assertFalse(window.config()['mask']['heat_adaptation'])
            self.assertIsNone(window.config()['mask']['heat_target'])
        finally:
            window.close()
            restored.close()
            window.deleteLater()
            restored.deleteLater()
            self.app.processEvents()
