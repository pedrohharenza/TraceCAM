"""Spot-relative overlap across generation modes and saved settings."""
import math
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from shapely.affinity import rotate, scale
from shapely.geometry import box

from tracecam.core import Calibration, Expose, Machine, generate
from tracecam.gerber import Copper
from tracecam.isolation import Isolation, generate_isolation
from tracecam.spacing import spot_spacing, validate_overlap
from tracecam.workspace import MaskSettings, clearing_fill, generate_mask
from tracecam.ui import DEFAULTS, MainWindow
from tracecam.session import save_session, restore_session


class OverlapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.machine = Machine(**{**DEFAULTS['machine'], 'laser_spot_x': .08, 'laser_spot_y': .04})

    def test_projected_width_and_validation(self):
        self.assertAlmostEqual(spot_spacing(.08, .04, 90, 50), .04)
        self.assertAlmostEqual(spot_spacing(.08, .04, 0, 50), .02)
        self.assertAlmostEqual(spot_spacing(.08, .04, 45, 50), math.hypot(.08, .04)/math.sqrt(2)/2)
        self.assertAlmostEqual(spot_spacing(.08, .04, 270, 50), .04)
        self.assertAlmostEqual(spot_spacing(.08, .04, 0, -50), .06)
        for value in (100, 101, math.nan, math.inf, -math.inf, True, '50'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_overlap(value)
        with self.assertRaisesRegex(ValueError, 'reduce overlap'):
            spot_spacing(.08, .04, 0, 99.99)

    def test_hatches_recalculate_for_each_direction_and_spot_size(self):
        region = box(5, 5, 5.4, 5.4)
        for angle, expected in ((0, 20), (90, 10), (180, 20), (270, 10)):
            with self.subTest(angle=angle):
                settings = MaskSettings(overlap_percent=50, hatch_angle=angle, finish_outline=False)
                lines = clearing_fill(region, (), settings, .04, .02)
                self.assertEqual(len(lines), expected)
                smaller = clearing_fill(region, (), settings, .02, .01)
                self.assertEqual(len(smaller), expected*2)
        # The legacy API retains exactly the original grid when overlap is absent.
        legacy = MaskSettings(hatch_spacing=.02, finish_outline=False)
        overlap = replace(legacy, overlap_percent=50, hatch_spacing=.3)
        self.assertEqual([p.wkb for p in clearing_fill(region, (), legacy, .04, .02)],
                         [p.wkb for p in clearing_fill(region, (), overlap, .04, .02)])

    def test_both_clearing_modes_use_overlap(self):
        profile = box(4, 4, 7, 7)
        opening = box(5, 5, 5.4, 5.4)
        settings = MaskSettings(overlap_percent=50, finish_outline=False)
        jobs = []
        for inverted, geometry in ((False, opening), (True, profile.difference(opening))):
            artwork = Copper(geometry, geometry.bounds, (0, 0), 1, 'overlap')
            job, _, _, _ = generate_mask(artwork, self.machine, settings, profile=profile,
                                         inverted=inverted, include_footprint=False)
            jobs.append(job)
            self.assertGreater(len(job.moves), 10)
        self.assertEqual(jobs[0].moves, jobs[1].moves)

    def test_isolation_offsets_follow_ellipse_including_diagonal_edges(self):
        for angle in (0, 37):
            geometry = rotate(box(8, 8, 10, 10), angle, origin='center')
            copper = Copper(geometry, geometry.bounds, (0, 0), 1, 'overlap')
            settings = Isolation(**{**DEFAULTS['isolation'], 'board_x': 0, 'board_y': 0,
                                    'board_width': 20, 'board_height': 20, 'overlap_percent': 50,
                                    'contour_count': 3, 'path_tolerance': 0})
            plan = generate_isolation(copper, self.machine, settings, include_footprint=False)
            self.assertFalse(plan.issues)
            self.assertEqual(len(plan.paths), 3)
            normalized = [scale(p, xfact=25, yfact=50, origin=(0, 0)) for p in plan.paths]
            for first, second in zip(normalized, normalized[1:]):
                # Half a spot diameter = one radius in normalized space.
                self.assertAlmostEqual(first.distance(second), 1, delta=.006)
            if angle == 0:
                a, b = plan.paths[:2]
                self.assertAlmostEqual(a.bounds[0]-b.bounds[0], .04, places=4)
                self.assertAlmostEqual(a.bounds[1]-b.bounds[1], .02, places=4)

    def test_calibration_horizontal_hatches_follow_y_spot(self):
        settings = Calibration(speeds=[600], powers=[100], origin_x=5, origin_y=5,
                               square_size=.4, gap=.2, overlap_percent=50)
        job = generate(self.machine, settings)
        ys = sorted({m.y for m in job.moves if isinstance(m, Expose) and m.x <= 5.4 and m.y <= 5.4})
        self.assertEqual(len(ys), 21)
        self.assertTrue(all(abs(b-a-.02) < 1e-9 for a, b in zip(ys, ys[1:])))

    def test_ui_and_session_keep_overlap_and_legacy_spacing(self):
        windows = [MainWindow(), MainWindow()]
        try:
            first, second = windows
            for section in ('isolation', 'mask', 'calibration'):
                self.assertEqual(first.config(section)[section]['overlap_percent'], 50)
                key = 'contour_offset' if section == 'isolation' else 'hatch_spacing'
                self.assertTrue(first.fields[section, key].isHidden())
                first.apply_config({'machine': DEFAULTS['machine'], section: DEFAULTS[section]})
                self.assertIsNone(first.config(section)[section]['overlap_percent'])
                self.assertIn('Legacy spacing:', first.fields[section, 'overlap_percent'].placeholderText())
            first.new_workspace()
            for section in ('isolation', 'mask', 'calibration'):
                self.assertEqual(first.config(section)[section]['overlap_percent'], 50)
            first.fields['mask', 'overlap_percent'].setText('65')
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)/'overlap.tracecam'
                save_session(first, path)
                restore_session(second, path)
                self.assertEqual(second.config('mask')['mask']['overlap_percent'], 65)
        finally:
            for window in windows:
                window.close()
                window.deleteLater()
            self.app.processEvents()
