"""Direction-dependent power across generation, cache, export and persistence."""
import copy
import math
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from tracecam.core import Expose, path_exposures
from tracecam.ui import DEFAULTS, MainWindow, IsolationCache, prepare
from tracecam.project import save_project, load_project
from tracecam.workspace import MaskSettings, SourceLayer, generate_mask, aligned_layers
from tracecam.core import Machine
from tracecam.export import gcode

SOURCE = Path(__file__).parent / 'fixtures/copper-simple.gbr'


class DirectionalPowerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_axis_diagonal_and_reverse_direction(self):
        for dx, dy, expected in ((1, 0, 100), (0, 1, 200), (1, 1, 150)):
            for sx in (-1, 1):
                for sy in (-1, 1):
                    move, = path_exposures([(2, 2), (2+sx*dx, 2+sy*dy)], 600, 80, 100, 200)
                    self.assertAlmostEqual(move.power, expected)
                    self.assertEqual(move.feed, 600)
        move, = path_exposures([(0, 0), (1, 1)], 600, 80, None, 200)
        self.assertEqual(move.power, 140)

    def test_directional_feed_blends_independently_of_power(self):
        for dx, dy, expected in ((1, 0, 900), (0, 1, 300), (1, 1, 600)):
            for sx in (-1, 1):
                for sy in (-1, 1):
                    move, = path_exposures([(2, 2), (2+sx*dx, 2+sy*dy)], 500, 80,
                                           feed_x=900, feed_y=300)
                    self.assertAlmostEqual(move.feed, expected)
                    self.assertEqual(move.power, 80)
        move, = path_exposures([(0, 0), (1, 1)], 500, 80, feed_x=900)
        self.assertEqual(move.feed, 700)

    def test_isolation_cache_and_project_preserve_directional_power(self):
        config = copy.deepcopy({'machine': DEFAULTS['machine'], 'isolation': DEFAULTS['isolation']})
        config['isolation'].update(contour_count=1, power_x=100, power_y=200, feed_x=900, feed_y=300)
        cache = IsolationCache()
        _, first, _ = cache.build(SOURCE, config, include_footprint=False)
        config['isolation']['power_x'] = 80
        config['isolation']['feed_x'] = 800
        _, cached, _ = cache.build(SOURCE, config, include_footprint=False)
        self.assertIs(first.paths, cached.paths)
        powers = {m.power for m in cached.job.moves if isinstance(m, Expose)}
        self.assertIn(80, powers)
        self.assertIn(200, powers)
        feeds = {m.feed for m in cached.job.moves if isinstance(m, Expose)}
        self.assertIn(800, feeds)
        self.assertIn(300, feeds)
        result = prepare(SOURCE, config, 'isolation', defer_exports=True, defer_footprint=True)
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'directional.tracecam'
            save_project(filename, config, SOURCE.name, SOURCE.read_bytes(), result,
                         dict(transform=[1, 0, 0, 1, 0, 0], center=[8, -10], visible={}))
            restored = load_project(filename)['result']
        self.assertEqual(restored['gcode_factory'](), result['gcode_factory']())
        self.assertEqual(gcode(cached.job), gcode(result['isolation_snapshot'].plan.job))
        config['isolation']['power_x'] = 1001
        with self.assertRaisesRegex(ValueError, 'max_power'):
            cache.build(SOURCE, config, include_footprint=False)

    def test_clearing_hatch_and_outline_powers(self):
        source = SourceLayer.read(SOURCE)
        artwork = aligned_layers([source], source.artwork.geometry.bounds[:2], (5, 5))[0]
        machine = Machine(**DEFAULTS['machine'])
        for angle, expected in ((0, 100), (45, 150), (90, 200)):
            settings = MaskSettings(power_x=100, power_y=200, hatch_angle=angle,
                                    hatch_spacing=.1, finish_outline=False, feed_x=900, feed_y=300)
            job, *_ = generate_mask(artwork, machine, settings, inverted=False, include_footprint=False)
            for start, move in zip(job.moves, job.moves[1:]):
                if isinstance(move, Expose):
                    # Rounding short diagonals to four decimals can shift their angle.
                    target = expected
                    if angle == 45:
                        dx, dy = abs(move.x-start.x), abs(move.y-start.y)
                        self.assertAlmostEqual(dx, dy, delta=.000101)
                        target = 100 + 100 * math.degrees(math.atan2(dy, dx)) / 90
                    self.assertAlmostEqual(move.power, target, delta=.1)
                    self.assertAlmostEqual(move.feed, 1500-target*6, delta=.6)
            settings = replace(settings, finish_outline=True)
            job, *_ = generate_mask(artwork, machine, settings, inverted=False, include_footprint=False)
            powers = {m.power for m in job.moves if isinstance(m, Expose)}
            self.assertIn(100, powers)
            self.assertIn(200, powers)
            feeds = {m.feed for m in job.moves if isinstance(m, Expose)}
            self.assertIn(900, feeds)
            self.assertIn(300, feeds)

    def test_ui_axis_fields_in_all_machining_modes_and_legacy_defaults(self):
        window = MainWindow()
        try:
            for mode, section in (('Isolation', 'isolation'), ('Area clearing', 'mask'),
                                  ('Inverted clearing', 'mask')):
                window.mode.setCurrentText(mode)
                self.assertNotIn((section, 'power'), window.fields)
                self.assertNotIn((section, 'feed'), window.fields)
                for axis in ('power_x', 'power_y', 'feed_x', 'feed_y'):
                    self.assertFalse(window.fields[section, axis].isHidden())
                window.fields[section, 'power_x'].setText('123')
                self.assertEqual(window.config()[section]['power_x'], 123)
                config = copy.deepcopy(window.config())
                config[section].pop('power_x')
                config[section]['power_y'] = None
                config[section]['power'] = 175
                config[section].pop('feed_x')
                config[section]['feed_y'] = None
                config[section]['feed'] = 725
                window.apply_config(config)
                self.assertEqual(window.config()[section]['power_x'], 175)
                self.assertEqual(window.config()[section]['power_y'], 175)
                self.assertEqual(window.config()[section]['feed_x'], 725)
                self.assertEqual(window.config()[section]['feed_y'], 725)
                window.fields[section, 'power_y'].clear()
                with self.assertRaises(ValueError):
                    window.config()
                window.fields[section, 'power_y'].setText('175')
            window.mode.setCurrentText('Calibration')
            self.assertIn(('calibration', 'powers'), window.fields)
            self.assertNotIn(('calibration', 'power_x'), window.fields)
        finally:
            window.close()

    def test_invalid_power_settings(self):
        for value in (0, -1, float('nan'), float('inf'), True, .000001):
            with self.subTest(value=value), self.assertRaises(ValueError):
                MaskSettings(power_x=value)
            with self.subTest(feed=value), self.assertRaises(ValueError):
                MaskSettings(feed_x=value)
