from dataclasses import asdict, replace
import json
import math
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from shapely.affinity import scale
from shapely.geometry import Point, box
from shapely.ops import unary_union

from tracecam.cli import export_isolation, main
from tracecam.core import Expose, Machine, Travel
from tracecam.export import gcode
from tracecam.gerber import Copper, load_copper
from tracecam.isolation import Isolation, generate_isolation, preview

ROOT = Path(__file__).resolve().parents[1]


class IsolationTests(unittest.TestCase):
    def test_deferred_footprint_preserves_checks_and_can_be_completed(self):
        from unittest.mock import patch
        from tracecam import isolation
        for geometry in (box(5, 5, 10, 10),
                         box(5, 5, 10, 10).union(box(10.01, 5, 15, 10))):
            copper = Copper(geometry, geometry.bounds, (0, 0), 1, 'fixture')
            eager = generate_isolation(copper, self.machine, self.settings)
            with patch.object(isolation, '_burn_footprint', wraps=isolation._burn_footprint) as burn:
                deferred = generate_isolation(copper, self.machine, self.settings, include_footprint=False)
                burn.assert_not_called()
                self.assertIsNone(deferred.footprint)
                self.assertEqual(deferred.job, eager.job)
                self.assertEqual(deferred.issues, eager.issues)
                self.assertEqual(deferred.geometry_issues, eager.geometry_issues)
                self.assertEqual(deferred.inaccessible.wkb, eager.inaccessible.wkb)
                full = isolation.with_burn_footprint(deferred)
                self.assertEqual(full.footprint.wkb, eager.footprint.wkb)
                self.assertEqual(full.job, deferred.job)
                self.assertIsNone(deferred.footprint)
                self.assertIs(isolation.with_burn_footprint(full), full)
                self.assertEqual(burn.call_count, 1)

    def test_bulk_coordinates_preserve_python_rounding_and_signed_zero(self):
        import numpy as np
        from shapely.geometry import LineString
        from tracecam.isolation import _rounded_ring_coordinates
        ties = [0.00005, 1.23445, 16.00005, -0.00005, -1.23445]
        values = [value for tie in ties for value in
                  (math.nextafter(tie, -math.inf), tie, math.nextafter(tie, math.inf))]
        pairs = [(-0.0, 0.0), (0.0, -0.0)] + [(value, -value) for value in values]
        pairs += pairs[-1:] + pairs[:1]
        ring = LineString(pairs)
        expected = []
        for x, y in ring.coords:
            point = (round(x, 4), round(y, 4))
            if not expected or point != expected[-1]:
                expected.append(point)
        actual = _rounded_ring_coordinates(ring)
        self.assertEqual(actual.tobytes(), np.asarray(expected, dtype=float).tobytes())

    def test_batch_generated_validation_matches_general_validator(self):
        from shapely.geometry import LineString
        from tracecam.core import MotionJob, validate_moves
        from tracecam.isolation import _validate_generated_paths
        good = [(5., 5.), (6., 5.), (6., 6.), (5., 5.)]
        cases = [(good, 600, 200), (good, .00001, 200), (good, 600, .00001),
                 (good, 600, 1000.00001), (good, math.inf, 200),
                 (good, 600, math.nan), (good, True, 200),
                 ([(0., 5.), *good], 600, 200),
                 ([(-.0001, 5.), *good], .00001, 200),
                 ([(50.0001, 5.), *good], 600, 200),
                 ([good[0], good[0], *good[1:]], 600, 200)]
        for coords, feed, power in cases:
            with self.subTest(coords=coords, feed=feed, power=power):
                # Include adjoining path endpoints and repeated passes: neither
                # introduces a zero-length exposure across laser-off travels.
                paths = [LineString(coords), LineString(good)]
                moves = []
                for points in (coords, good):
                    for _ in range(3):
                        moves.append(Travel(*points[0]))
                        moves.extend(Expose(x, y, feed, power) for x, y in points[1:])
                job = MotionJob(self.machine, tuple(moves), 3)
                def outcome(function):
                    try:
                        function()
                    except ValueError as error:
                        return str(error)
                self.assertEqual(outcome(lambda: validate_moves(job)),
                                 outcome(lambda: _validate_generated_paths(job, paths, feed, power)))

    def test_spatial_groups_keep_every_path_whole_and_deterministic(self):
        from tracecam.isolation import _path_groups
        paths = [Point(x, y).buffer(1, quad_segs=16+x).exterior
                 for x in range(6) for y in range(3)]
        paths.append(box(-20, -20, 20, 20).exterior)
        original = [p.wkb for p in paths]
        groups = _path_groups(paths, 4)
        self.assertEqual(len(groups), 4)
        self.assertTrue(all(groups))
        self.assertCountEqual([id(p) for group in groups for p in group], [id(p) for p in paths])
        self.assertEqual([[p.wkb for p in group] for group in groups],
                         [[p.wkb for p in group] for group in _path_groups(paths, 4)])
        self.assertEqual([p.wkb for p in paths], original)

    def test_grouped_footprint_matches_single_buffer_across_boundaries(self):
        from shapely.geometry import LineString
        from tracecam.isolation import _burn_footprint
        paths = [box(-10, -10, 10, 10).exterior,
                 box(-9, -9, 9, 9).exterior,
                 LineString([(-20, 0), (20, 0)]),
                 LineString([(0, -20), (0, 20)]),
                 Point(40, 40).buffer(4, quad_segs=64).exterior,
                 Point(40, 40).buffer(4.1, quad_segs=64).exterior]
        original = [p.wkb for p in paths]
        baseline = _burn_footprint(paths, .02, .01, workers=1)
        for workers in (2, 4):
            actual = _burn_footprint(paths, .02, .01, workers=workers)
            self.assertTrue(actual.is_valid)
            self.assertLess(actual.symmetric_difference(baseline).area, 1e-10)
            self.assertLess(actual.boundary.hausdorff_distance(baseline.boundary), 1e-10)
            self.assertFalse(actual.covers(Point(.1, .05)))
        self.assertEqual([p.wkb for p in paths], original)

    def test_parallel_final_geometry_matches_serial_output(self):
        from functools import partial
        from unittest.mock import patch
        from tracecam.isolation import _finish_geometry
        for geometry in (box(5, 5, 10, 10),
                         box(5, 5, 15, 15).difference(box(8, 8, 12, 12)),
                         box(5, 5, 10, 10).union(box(10.01, 5, 15, 10))):
            with patch('tracecam.isolation._finish_geometry', partial(_finish_geometry, parallel=False)):
                serial = self.plan(geometry, contour_count=3)
            parallel = self.plan(geometry, contour_count=3)
            self.assertEqual(parallel.job, serial.job)
            self.assertEqual([p.wkb for p in parallel.paths], [p.wkb for p in serial.paths])
            self.assertEqual(parallel.footprint.wkb, serial.footprint.wkb)
            self.assertEqual(parallel.inaccessible.wkb, serial.inaccessible.wkb)
            self.assertEqual(parallel.issues, serial.issues)
            self.assertEqual(parallel.geometry_issues, serial.geometry_issues)

    def test_final_geometry_overlaps_and_keeps_callbacks_on_caller(self):
        import threading
        from unittest.mock import patch
        from tracecam.isolation import _finish_geometry
        started, checked, finished = threading.Event(), threading.Event(), threading.Event()
        caller = threading.get_ident()
        shape = box(0, 0, 1, 1)
        callbacks = []
        def burn(*args):
            started.set()
            if not checked.wait(5):
                raise AssertionError('Copper checks did not overlap burn calculation')
            finished.set()
            return shape
        def inaccessible(*args):
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(finished.is_set())
                return shape, True
            finally:
                checked.set()
        with patch('tracecam.isolation._burn_footprint', burn), \
                patch('tracecam.isolation._inaccessible_copper', inaccessible):
            result = _finish_geometry([], [], shape, shape, 1, 1, 1,
                                      lambda *args: callbacks.append(threading.get_ident()))
        self.assertEqual(result, (shape, True, shape))
        self.assertTrue(finished.is_set())
        self.assertEqual(callbacks, [caller])

    def test_final_geometry_propagates_failures_from_either_calculation(self):
        from unittest.mock import patch
        from tracecam.isolation import _finish_geometry
        shape = box(0, 0, 1, 1)
        for failure in ('_burn_footprint', '_inaccessible_copper'):
            with self.subTest(failure=failure), \
                    patch('tracecam.isolation._burn_footprint', return_value=shape), \
                    patch('tracecam.isolation._inaccessible_copper', return_value=(shape, False)), \
                    patch('tracecam.isolation.' + failure, side_effect=ValueError('geometry failed')):
                with self.assertRaisesRegex(ValueError, 'geometry failed'):
                    _finish_geometry([], [], shape, shape, 1, 1, 1, lambda *args: None)

    def test_parallel_contours_match_serial_order_and_geometry(self):
        from tracecam.isolation import _contours
        geometry = Point(10, 10).buffer(3, quad_segs=128).difference(
            Point(10, 10).buffer(1, quad_segs=128)).union(box(14, 10, 15, 11))
        original = geometry.wkb
        for count in (1, 2, 5, 9):
            expected = [g.wkb for g in _contours(geometry, count, .01, workers=1)]
            for workers in (2, 4):
                with self.subTest(count=count, workers=workers):
                    self.assertEqual([g.wkb for g in _contours(geometry, count, .01,
                                                             workers=workers)], expected)
        self.assertEqual(geometry.wkb, original)

    def test_parallel_contour_errors_reach_caller(self):
        from unittest.mock import patch
        from tracecam.isolation import _contours
        with patch('tracecam.isolation._offset_contour', side_effect=ValueError('offset failed')):
            with self.assertRaisesRegex(ValueError, 'offset failed'):
                list(_contours(box(0, 0, 1, 1), 5, .01, workers=4))

    def test_indexed_clearance_matches_whole_copper_including_containment(self):
        from shapely import STRtree
        from shapely.geometry import LineString
        from tracecam.isolation import _clearance_violation, polygons
        copper = box(0, 0, 10, 10).difference(box(3, 3, 7, 7)).union(box(20, 0, 21, 1))
        tree = STRtree(list(polygons(copper)))
        lines = [LineString(coords) for coords in (
            [(1, 1), (2, 2)], [(-2, 5), (12, 5)], [(4, 4), (6, 6)],
            [(30, 30), (31, 31)], [(0, -1), (10, -1)],
            [(0, -.999999), (10, -.999999)], [(0, -1.000001), (10, -1.000001)])]
        for line in lines:
            self.assertEqual(_clearance_violation(line, tree, 1), line.distance(copper) < 1)

    def test_pre_simplified_offsets_preserve_precision_and_features(self):
        from tracecam.isolation import _contours, CONTOUR_TOLERANCE, RESOLUTION, polygons
        shapes = [
            Point(10, 10).buffer(3, quad_segs=128).difference(Point(10, 10).buffer(1, quad_segs=128)),
            box(1, 1, 5, 5).union(box(5.1, 1, 9, 5)),
            box(1, 1, 9, 9).difference(box(4, 4, 4.02, 8)),
        ]
        for geometry in shapes:
            first = geometry.buffer(.02, quad_segs=RESOLUTION)
            original = first.wkb
            actual = list(_contours(first, 5, .01))
            source = first.simplify(CONTOUR_TOLERANCE/5, preserve_topology=True)
            for lane, contour in enumerate(actual):
                raw = first if lane == 0 else first.buffer(lane*.01, quad_segs=RESOLUTION)
                baseline = raw.simplify(CONTOUR_TOLERANCE, preserve_topology=True).normalize()
                self.assertTrue(contour.is_valid)
                self.assertEqual(len(list(polygons(contour))), len(list(polygons(baseline))))
                self.assertEqual(sum(len(p.interiors) for p in polygons(contour)),
                                 sum(len(p.interiors) for p in polygons(baseline)))
                self.assertLessEqual(contour.boundary.hausdorff_distance(raw.boundary),
                                     CONTOUR_TOLERANCE+1e-9)
                if lane == 0:
                    self.assertEqual(contour.wkb, baseline.wkb)
                else:
                    scalar = source.buffer(lane*.01, quad_segs=RESOLUTION).simplify(
                        CONTOUR_TOLERANCE*4/5, preserve_topology=True).normalize()
                    self.assertEqual(contour.wkb, scalar.wkb)
            self.assertEqual(first.wkb, original)

    def setUp(self):
        self.machine = Machine('grbl-1.1', 50, 50, 1000, 'M4', 50, 50, 0.2, 0.1)
        self.settings = Isolation(0, 0, 40, 40, 5, 5, 600, 200, 1, 0.05)

    def plan(self, geometry=None, **settings):
        geometry = box(5, 5, 10, 10) if geometry is None else geometry
        copper = Copper(geometry, geometry.bounds, (0, 0), 1, 'fixture')
        return generate_isolation(copper, self.machine, replace(self.settings, **settings))

    def test_collapsed_contours_warn_and_preserve_locations(self):
        from unittest.mock import patch
        from tracecam.isolation import with_burn_footprint
        baseline = self.plan()
        tiny = box(20.00001, 20.00001, 20.00002, 20.00002)
        valid = box(4, 4, 11, 11)
        for deferred in (False, True):
            with patch('tracecam.isolation._contours', return_value=[unary_union([valid, tiny])]):
                copper = Copper(baseline.copper, baseline.copper.bounds, (0, 0), 1, 'fixture')
                plan = generate_isolation(copper, self.machine, self.settings,
                                          include_footprint=not deferred)
            self.assertFalse(plan.issues)
            self.assertTrue(any('collapsed at export precision' in w for w in plan.warnings))
            self.assertTrue(plan.inaccessible.covers(tiny.boundary))
            self.assertEqual(len(plan.paths), 1)
            self.assertTrue(gcode(plan.job))
            complete = with_burn_footprint(plan)
            self.assertEqual(complete.warnings, plan.warnings)
            self.assertEqual(complete.inaccessible.wkb, plan.inaccessible.wkb)

    def test_all_collapsed_contours_still_fail(self):
        from unittest.mock import patch
        with patch('tracecam.isolation._contours', return_value=[box(20.00001, 20.00001, 20.00002, 20.00002)]):
            with self.assertRaisesRegex(ValueError, 'no isolation paths'):
                self.plan()

    def test_elliptical_offset_and_rounded_footprint_clearance(self):
        plan = self.plan()
        self.assertFalse(plan.issues)
        self.assertEqual(len(plan.paths), 1)
        x0, y0, x1, y1 = plan.paths[0].bounds
        self.assertAlmostEqual(5 - x0, 0.1, delta=0.005)
        self.assertAlmostEqual(5 - y0, 0.05, delta=0.003)
        normalized_copper = scale(plan.copper, xfact=10, yfact=20, origin=(0, 0))
        for path in plan.paths:
            normalized_path = scale(path, xfact=10, yfact=20, origin=(0, 0))
            self.assertGreater(normalized_path.distance(normalized_copper), 1)
            self.assertTrue(path.is_ring)
        self.assertEqual(plan.footprint.intersection(plan.copper).area, 0)
        self.assertTrue(plan.board.covers(plan.footprint))

    def test_etching_compensation_expands_copper_in_physical_mm(self):
        original = self.plan(contour_count=2)
        zero = self.plan(contour_count=2, etching_compensation=0)
        self.assertEqual(original.job.moves, zero.job.moves)
        compensated = self.plan(contour_count=2, etching_compensation=.02)
        self.assertFalse(compensated.issues)
        self.assertFalse(compensated.warnings)
        self.assertEqual(compensated.copper.bounds, (4.98, 4.98, 10.02, 10.02))
        self.assertEqual(compensated.footprint.intersection(compensated.copper).area, 0)
        for old, new in zip(original.paths, compensated.paths):
            for index, sign in enumerate((-1, -1, 1, 1)):
                self.assertAlmostEqual(new.bounds[index]-old.bounds[index], sign*.02, delta=.0002)
        overlapped = self.plan(contour_count=2, etching_compensation=.02, overlap_percent=50)
        self.assertFalse(overlapped.issues)
        self.assertTrue(overlapped.copper.equals(compensated.copper))

    def test_etching_compensation_shrinks_holes_and_warns_on_merges(self):
        shape = box(5, 5, 15, 15).difference(box(8, 8, 12, 12))
        compensated = self.plan(shape, etching_compensation=.02)
        self.assertEqual(compensated.copper.interiors[0].bounds, (8.02, 8.02, 11.98, 11.98))
        self.assertEqual(len(compensated.paths), 2)
        for shape in (unary_union([box(5, 5, 6, 8), box(6.03, 5, 7, 8)]),
                      box(5, 5, 10, 10).difference(box(7, 7, 7.03, 7.03))):
            with self.subTest(shape=shape):
                plan = self.plan(shape, etching_compensation=.02)
                self.assertTrue(any('Etching compensation joined' in w for w in plan.warnings))

    def test_etching_compensation_validation_and_board_limit(self):
        for value in (-.01, True, math.nan, math.inf):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.plan(etching_compensation=value)
        with self.assertRaisesRegex(ValueError, 'Etching compensation.*beyond the board'):
            self.plan(board_x=5, board_y=5, board_width=5, board_height=5, etching_compensation=.02)

    def test_holes_and_connected_shapes(self):
        geometry = box(5, 5, 15, 15).difference(box(8, 8, 12, 12))
        plan = self.plan(geometry)
        self.assertFalse(plan.issues)
        self.assertEqual(len(plan.paths), 2)
        connected = unary_union([box(5, 5, 8, 8), box(7, 6, 12, 7)])
        self.assertEqual(len(self.plan(connected).paths), 1)

    def test_narrow_gap_and_vanishing_hole_warn_without_blocking_export(self):
        for shape in (unary_union([box(5, 5, 6, 8), box(6.08, 5, 7, 8)]),
                      box(5, 5, 10, 10).difference(box(7, 7, 7.05, 7.05))):
            with self.subTest(shape=shape):
                plan = self.plan(shape)
                self.assertFalse(plan.issues)
                self.assertTrue(plan.warnings)
                self.assertGreater(plan.inaccessible.length, 0)
                self.assertEqual(plan.footprint.intersection(shape).area, 0)

    def test_explicit_contours_offset_and_repeated_passes(self):
        single = self.plan(contour_count=5, contour_offset=0.05, path_tolerance=0)
        repeated = self.plan(contour_count=5, contour_offset=0.05, passes=2, path_tolerance=0)
        self.assertFalse(single.issues)
        self.assertEqual(single.contour_count, 5)
        self.assertEqual(len(single.paths), 5)
        self.assertEqual(len(repeated.job.moves), 2 * len(single.job.moves))
        self.assertGreater(single.footprint.bounds[2], 10.3)
        self.assertEqual(single.job.moves, self.plan(contour_count=5, contour_offset=0.05, path_tolerance=0).job.moves)
        for a, b in zip(single.paths, single.paths[1:]):
            for axis in (0, 1):
                self.assertAlmostEqual(a.bounds[axis] - b.bounds[axis], 0.05, places=4)
            for axis in (2, 3):
                self.assertAlmostEqual(b.bounds[axis] - a.bounds[axis], 0.05, places=4)

    def test_large_isolation_job_exports_without_movement_cap(self):
        plan = self.plan(contour_count=20, passes=100)
        self.assertFalse(plan.issues)
        self.assertGreater(len(plan.job.moves), 100_000)
        motion_count = sum(line.startswith(('G0 ', 'G1 ')) for line in gcode(plan.job).splitlines())
        self.assertEqual(motion_count, len(plan.job.moves))

    def test_offset_for_diagonals_and_holes(self):
        from shapely.affinity import rotate
        geometry = rotate(box(10, 10, 20, 20).difference(Point(15, 15).buffer(2)), 30)
        plan = self.plan(geometry, contour_count=2, contour_offset=0.05, path_tolerance=0)
        self.assertFalse(plan.issues)
        self.assertEqual(len(plan.paths), 4)
        first, second = plan.paths[:2], plan.paths[2:]
        for path in second:
            boundary = unary_union(first)
            # Both exterior growth and internal-hole shrinkage stay 0.05 mm
            # away from the original path, also along non-axis-aligned edges.
            for point in list(path.coords)[::max(1, len(path.coords)//20)]:
                self.assertAlmostEqual(Point(point).distance(boundary), 0.05, delta=0.0002)

    def test_movement_simplification_preserves_loops_clearance_and_error_budget(self):
        from shapely import hausdorff_distance
        self.machine = replace(self.machine, xy_step=0)  # Test the independent path tolerance.
        geometry = box(5, 5, 15, 15).difference(Point(10, 10).buffer(2, quad_segs=128))
        original = self.plan(geometry, contour_count=3, path_tolerance=0)
        optimized = self.plan(geometry, contour_count=3, path_tolerance=.0005)
        self.assertFalse(optimized.issues)
        self.assertLess(len(optimized.job.moves), len(original.job.moves))
        self.assertEqual(len(optimized.paths), len(original.paths))
        for before, after in zip(original.paths, optimized.paths):
            self.assertTrue(after.is_ring)
            self.assertLessEqual(hausdorff_distance(before, after, densify=.1), .0005)
        self.assertEqual(optimized.footprint.intersection(geometry).area, 0)
        self.assertTrue(optimized.board.covers(optimized.footprint))
        self.assertEqual(optimized.job, self.plan(geometry, contour_count=3).job)

    def test_microstep_merging_keeps_loops_and_limits_deviation(self):
        from shapely import hausdorff_distance
        from tracecam.microsteps import short_count
        original = self.plan(path_tolerance=0)
        merged = self.plan(passes=2, power_x=100, power_y=300)
        self.assertFalse(merged.issues)
        self.assertFalse(merged.warnings)
        self.assertLess(len(merged.job.moves), len(original.job.moves))
        self.assertEqual(len(merged.paths), len(original.paths))
        for before, after in zip(original.paths, merged.paths):
            self.assertTrue(after.is_ring)
            self.assertEqual(before.coords[0], after.coords[0])
            self.assertFalse(short_count(list(after.coords), self.machine.xy_step))
            self.assertLessEqual(hausdorff_distance(before, after, densify=.1), self.machine.xy_step/2)
        self.assertTrue(merged.board.covers(merged.footprint))
        self.assertTrue(merged.footprint.disjoint(merged.copper))
        self.assertEqual(gcode(merged.job).splitlines().count('M4 S0'), 2)

    def test_unmergeable_ring_is_preserved_with_warning(self):
        from tracecam.isolation import _step_checked_path
        from shapely import STRtree
        import numpy as np
        coords = np.array([[1., 1.], [1.004, 1.], [1.002, 1.003], [1., 1.]])
        checked, remaining = _step_checked_path(coords, .0125, .0005, .1, .05,
                                                 STRtree([]), 1., box(0, 0, 5, 5))
        self.assertEqual(checked[0].tolist(), coords.tolist())
        self.assertEqual(remaining, 3)
        self.assertTrue(any('microstep' in w for w in self.plan(path_tolerance=0).warnings))

    def test_step_uses_axis_distance_and_preserves_endpoints(self):
        from tracecam.microsteps import merge_short, short_count
        points = [(0, 0), (.01, .01), (.02, .02), (.024, .024)]
        self.assertEqual(short_count(points, .0125), 3)
        self.assertEqual(merge_short(points, .0125, .00625), [points[0], points[-1]])
        self.assertEqual(merge_short(points, 0, 0), points)
        corner = [(0, 0), (.011, 0), (.011, .011)]
        self.assertEqual(merge_short(corner, .0125, .00625), corner)
        for invalid in (-1, math.nan, math.inf, True):
            with self.assertRaises(ValueError):
                replace(self.machine, xy_step=invalid)

    def test_simplification_falls_back_when_rounded_candidate_is_unsafe(self):
        from unittest.mock import patch
        from tracecam.isolation import _optimized_path, _rounded_ring_coordinates
        from shapely import STRtree
        coords = _rounded_ring_coordinates(Point(10, 10).buffer(2, quad_segs=64).exterior)
        with patch('tracecam.isolation._clearance_violation', side_effect=[True, True, True, False]):
            fallback = _optimized_path(coords, .01, .1, .05, STRtree([]), 1, box(0, 0, 40, 40))
        self.assertEqual(fallback[0].tolist(), coords.tolist())
        self.assertFalse(fallback[3])
        self.assertFalse(fallback[4])
        for failure in ('copper', 'bounds'):
            with self.subTest(failure=failure):
                # Every simplified attempt fails; the original remains available
                # and retains its blocking issue rather than silently dropping it.
                with patch('tracecam.isolation._clearance_violation', return_value=failure == 'copper'):
                    result = _optimized_path(coords, .01, .1, .05, STRtree([]), 1,
                                             box(0, 0, 40, 40) if failure == 'copper' else box(0, 0, 1, 1))
                self.assertEqual(result[0].tolist(), coords.tolist())
                self.assertTrue(result[3] if failure == 'copper' else result[4])

    def test_board_bounds_and_invalid_settings(self):
        for count in (1, 101, 999):
            self.assertEqual(replace(self.settings, contour_count=count).contour_count, count)
        self.assertTrue(self.plan(board_x=5, board_y=5, board_width=5, board_height=5).issues)
        for values in ({'board_width': 51}, {'board_width': 1}, {'power': 1001},
                       {'contour_count': 0}, {'contour_count': 1000}, {'contour_count': True},
                       {'contour_count': 1.5}, {'contour_offset': 0}, {'contour_offset': -0.1},
                       {'contour_offset': math.inf}, {'contour_offset': 0.00001}, {'passes': True},
                       {'passes': 0}, {'feed': math.nan}, {'path_tolerance': -1},
                       {'path_tolerance': math.nan}, {'path_tolerance': math.inf}, {'path_tolerance': True}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.plan(**values)

    def test_gcode_state_and_exact_motion_coordinates(self):
        plan = self.plan(unary_union([box(5, 5, 7, 7), box(10, 10, 12, 12)]))
        lines = gcode(plan.job).splitlines()
        motion = [line for line in lines if line.startswith(('G0 ', 'G1 '))]
        self.assertEqual(len(motion), len(plan.job.moves))
        for index, line in enumerate(lines):
            if line.startswith('G0 '):
                self.assertEqual(lines[index-1], 'M5')
                self.assertIn('S0', line)
            if line.startswith('G1 '):
                self.assertTrue(lines[index-1] == 'M4 S0' or lines[index-1].startswith('G1 '))
                self.assertIn('F600 S200', line)
        for line, move in zip(motion, plan.job.moves):
            parts = dict((p[0], float(p[1:])) for p in line.split()[1:])
            self.assertEqual((parts['X'], parts['Y']), (move.x, move.y))
        self.assertEqual(lines.count('M4 S0'), len(plan.paths))
        self.assertEqual(lines[-2:], ['M5', 'S0'])
        m3 = replace(plan.job, machine=replace(self.machine, laser_mode='M3'))
        self.assertIn('M3 S0\nG1', gcode(m3))

    def test_preview_uses_exported_movements(self):
        plan = self.plan()
        root = ET.fromstring(preview(plan))
        ns = {'s': 'http://www.w3.org/2000/svg'}
        paths = root.findall('.//s:g[@id="movement-centerlines"]/s:path', ns)
        self.assertEqual(len(paths), len(plan.job.moves)-1)
        for node, a, b in zip(paths, plan.job.moves, plan.job.moves[1:]):
            self.assertEqual(node.attrib['d'], f'M {a.x},{a.y} L {b.x},{b.y}')

    def test_successful_export_and_reproduction(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'job'
            source = ROOT / 'tests/fixtures/copper-simple.gbr'
            config = ROOT / 'examples/isolation.json'
            plan = export_isolation(source, config, output)
            self.assertFalse(plan.issues)
            self.assertEqual({p.name for p in output.iterdir()},
                             {'isolation.svg', 'isolation.gcode', 'settings.json', 'report.json'})
            export_isolation(source, output / 'settings.json', Path(directory) / 'repeat')
            self.assertEqual((output / 'isolation.gcode').read_bytes(),
                             (Path(directory) / 'repeat/isolation.gcode').read_bytes())
            with self.assertRaises(ValueError):
                export_isolation(source, config, output)

    def test_reference_warnings_preserve_diagnostics_and_allow_gcode(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'blocked'
            config = Path(directory) / 'config.json'
            config.write_text(json.dumps({'machine': asdict(self.machine), 'isolation': asdict(self.settings)}))
            result = main(['isolate', '--input', str(ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr'),
                           '--config', str(config), '--output', str(output)])
            self.assertEqual(result, 0)
            self.assertTrue((output / 'isolation.gcode').exists())
            self.assertTrue((output / 'isolation.svg').exists())
            report = json.loads((output / 'report.json').read_text())
            self.assertTrue(report['gcode_exported'])
            self.assertFalse(report['issues'])
            self.assertTrue(report['warnings'])
            self.assertGreater(report['inaccessible_boundary_mm'], 0)


if __name__ == '__main__':
    unittest.main()
