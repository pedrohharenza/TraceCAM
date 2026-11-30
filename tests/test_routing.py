"""Whole-pad routing, distance accounting, cancellation and persistence."""
import json
import math
import os
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from shapely.geometry import box, MultiPolygon
from tracecam.cancellation import OperationCancelled, cancellation_scope, checkpoint
from tracecam.core import Travel, Expose, Machine
from tracecam.routing import optimize_pad_order, TravelReport
from tracecam.workspace import SourceLayer, MaskSettings, generate_mask
from tracecam.ui import DEFAULTS, MainWindow, prepare_workspace
from tracecam.project import save_project, load_project


def blocks(job):
    result = []
    for move in job.moves:
        if isinstance(move, Travel) and move.feed is None:
            result.append([])
        result[-1].append(move)
    return [tuple(block) for block in result]


def travel_length(parts):
    return sum(math.hypot(a[-1].x-b[0].x, a[-1].y-b[0].y) for a, b in zip(parts, parts[1:]))


class RoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_actual_endpoints_fixed_start_and_deterministic_improvement(self):
        parts = [(Travel(0, 0), Expose(100, 0, 600, 100)),
                 (Travel(2, 0), Expose(2, 1, 600, 100)),
                 (Travel(101, 0), Expose(101, 1, 600, 100)),
                 (Travel(3, 0), Expose(3, 1, 600, 100))]
        order, report = optimize_pad_order(parts, [10, 20, 30, 40])
        self.assertEqual(order[:2], [0, 2])
        self.assertEqual(sorted(order), [0, 1, 2, 3])
        self.assertLess(report.after_mm, report.before_mm)
        self.assertAlmostEqual(report.before_mm, travel_length(parts))
        self.assertAlmostEqual(report.after_mm, travel_length([parts[i] for i in order]))
        self.assertEqual(report.opening_order, tuple([10, 20, 30, 40][i] for i in order))
        self.assertEqual(optimize_pad_order(parts, [10, 20, 30, 40]), (order, report))
        unchanged, limited = optimize_pad_order(parts, range(4), max_evaluations=0)
        self.assertEqual(unchanged, list(range(4)))
        self.assertEqual(limited.after_mm, limited.before_mm)

    def test_empty_single_and_two_pad_jobs_and_validation(self):
        for n in (0, 1, 2):
            parts = [(Travel(i, 0), Expose(i, 1, 600, 100)) for i in range(n)]
            order, report = optimize_pad_order(parts, list(range(n)))
            self.assertEqual(order, list(range(n)))
            self.assertEqual(report.before_mm, report.after_mm)
        self.assertFalse(MaskSettings().optimize_travel)
        with self.assertRaises(ValueError):
            MaskSettings(optimize_travel='yes')
        with self.assertRaises(ValueError):
            TravelReport(1, 2, (0, 1))

    def test_cancel_during_routing(self):
        parts = [(Travel(i, 0), Expose(i, 1, 600, 100)) for i in range(50)]
        event = Event()
        calls = 0
        def stop():
            nonlocal calls
            calls += 1
            if calls == 4:
                event.set()
            checkpoint()
        with cancellation_scope(event), patch('tracecam.routing.checkpoint', side_effect=stop):
            with self.assertRaises(OperationCancelled):
                optimize_pad_order(parts, range(50))
            event.clear()
        self.assertEqual(calls, 4)

    def test_both_modes_preserve_every_complete_pad_and_heating_report(self):
        source = SourceLayer.read(Path(__file__).parent/'fixtures/copper-simple.gbr')
        split = box(5, 10, 6, 11).union(box(7, 10, 8, 11)).union(box(6, 10.49, 7, 10.51))
        shape = MultiPolygon([box(5, 5, 5.5, 5.5), box(15, 15, 16, 16),
                              box(6, 5, 6.5, 5.5), box(17, 15, 18, 16), split,
                              box(9, 5, 10, 6).difference(box(9.3, 5.3, 9.7, 5.7)),
                              box(12, 12, 12.01, 12.01)])
        boundary = box(4, 4, 19, 19)
        machine = Machine(**{**DEFAULTS['machine'], 'laser_spot_x': .08, 'laser_spot_y': .04})
        for inverted in (False, True):
            for finish in (False, True):
                settings = MaskSettings(hatch_spacing=.08, hatch_angle=37, passes=2,
                                        finish_outline=finish, heat_adaptation=True,
                                        heat_target=.01, heat_min_power=1)
                artwork = replace(source.artwork, geometry=boundary.difference(shape) if inverted else shape)
                before, _, before_burn, _ = generate_mask(artwork, machine, settings, boundary, inverted=inverted)
                after, _, after_burn, _ = generate_mask(artwork, machine, replace(settings, optimize_travel=True),
                                                       boundary, inverted=inverted)
                original, optimized = blocks(before), blocks(after)
                self.assertEqual(original[0], optimized[0])
                self.assertCountEqual(original, optimized)
                self.assertCountEqual(before.heat_reports, after.heat_reports)
                self.assertEqual(tuple(r.opening_index for r in after.heat_reports), after.travel_report.opening_order)
                self.assertAlmostEqual(after.travel_report.before_mm, travel_length(original))
                self.assertAlmostEqual(after.travel_report.after_mm, travel_length(optimized))
                self.assertLessEqual(travel_length(optimized), travel_length(original))
                self.assertLess(before_burn.symmetric_difference(after_burn).area, 1e-9)

    def test_saved_project_and_diagnostics_keep_route_without_regeneration(self):
        source = SourceLayer.read(Path(__file__).parent/'fixtures/copper-simple.gbr')
        config = {'machine': DEFAULTS['machine'], 'mask': {**asdict(MaskSettings()), 'optimize_travel': True}}
        result = prepare_workspace([source], source.artwork.geometry.bounds[:2], 0, config, 'clearing')
        self.assertIn('Between-pad travel:', MainWindow.result_summary(result))
        expected = result['gcode_factory']()
        report = result['clearing_snapshot'].job.travel_report
        artifacts = result['artifact_factory']()
        self.assertEqual(json.loads(artifacts['report.json'])['travel_optimization']['before_mm'], report.before_mm)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'route.tracecam'
            view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
            save_project(path, config, source.name, source.data, result, view)
            with patch('tracecam.routing.optimize_pad_order', side_effect=AssertionError('No rerouting')):
                restored = load_project(path)['result']
            self.assertEqual(restored['gcode_factory'](), expected)
            self.assertEqual(restored['clearing_snapshot'].job.travel_report, report)
            self.assertEqual(restored['travel_summary'], result['travel_summary'])
