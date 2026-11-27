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
            self.assertEqual(first.wkb, original)

    def setUp(self):
        self.machine = Machine('grbl-1.1', 50, 50, 1000, 'M4', 50, 50, 0.2, 0.1)
        self.settings = Isolation(0, 0, 40, 40, 5, 5, 600, 200, 1, 0.05)

    def plan(self, geometry=None, **settings):
        geometry = box(5, 5, 10, 10) if geometry is None else geometry
        copper = Copper(geometry, geometry.bounds, (0, 0), 1, 'fixture')
        return generate_isolation(copper, self.machine, replace(self.settings, **settings))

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

    def test_holes_and_connected_shapes(self):
        geometry = box(5, 5, 15, 15).difference(box(8, 8, 12, 12))
        plan = self.plan(geometry)
        self.assertFalse(plan.issues)
        self.assertEqual(len(plan.paths), 2)
        connected = unary_union([box(5, 5, 8, 8), box(7, 6, 12, 7)])
        self.assertEqual(len(self.plan(connected).paths), 1)

    def test_narrow_gap_and_vanishing_hole_block_export(self):
        for shape in (unary_union([box(5, 5, 6, 8), box(6.08, 5, 7, 8)]),
                      box(5, 5, 10, 10).difference(box(7, 7, 7.05, 7.05))):
            with self.subTest(shape=shape):
                plan = self.plan(shape)
                self.assertTrue(plan.issues)
                self.assertGreater(plan.inaccessible.length, 0)
                self.assertEqual(plan.footprint.intersection(shape).area, 0)

    def test_explicit_contours_offset_and_repeated_passes(self):
        single = self.plan(contour_count=5, contour_offset=0.05)
        repeated = self.plan(contour_count=5, contour_offset=0.05, passes=2)
        self.assertFalse(single.issues)
        self.assertEqual(single.contour_count, 5)
        self.assertEqual(len(single.paths), 5)
        self.assertEqual(len(repeated.job.moves), 2 * len(single.job.moves))
        self.assertGreater(single.footprint.bounds[2], 10.3)
        self.assertEqual(single.job.moves, self.plan(contour_count=5, contour_offset=0.05).job.moves)
        for a, b in zip(single.paths, single.paths[1:]):
            for axis in (0, 1):
                self.assertAlmostEqual(a.bounds[axis] - b.bounds[axis], 0.05, places=4)
            for axis in (2, 3):
                self.assertAlmostEqual(b.bounds[axis] - a.bounds[axis], 0.05, places=4)

    def test_large_isolation_job_exports_without_movement_cap(self):
        plan = self.plan(contour_count=10, passes=100)
        self.assertFalse(plan.issues)
        self.assertGreater(len(plan.job.moves), 100_000)
        motion_count = sum(line.startswith(('G0 ', 'G1 ')) for line in gcode(plan.job).splitlines())
        self.assertEqual(motion_count, len(plan.job.moves))

    def test_offset_for_diagonals_and_holes(self):
        from shapely.affinity import rotate
        geometry = rotate(box(10, 10, 20, 20).difference(Point(15, 15).buffer(2)), 30)
        plan = self.plan(geometry, contour_count=2, contour_offset=0.05)
        self.assertFalse(plan.issues)
        self.assertEqual(len(plan.paths), 4)
        first, second = plan.paths[:2], plan.paths[2:]
        for path in second:
            boundary = unary_union(first)
            # Both exterior growth and internal-hole shrinkage stay 0.05 mm
            # away from the original path, also along non-axis-aligned edges.
            for point in list(path.coords)[::max(1, len(path.coords)//20)]:
                self.assertAlmostEqual(Point(point).distance(boundary), 0.05, delta=0.0002)

    def test_board_bounds_and_invalid_settings(self):
        self.assertTrue(self.plan(board_x=5, board_y=5, board_width=5, board_height=5).issues)
        for values in ({'board_width': 51}, {'board_width': 1}, {'power': 1001},
                       {'contour_count': 0}, {'contour_count': 101}, {'contour_count': True},
                       {'contour_count': 1.5}, {'contour_offset': 0}, {'contour_offset': -0.1},
                       {'contour_offset': math.inf}, {'contour_offset': 0.00001}, {'passes': True},
                       {'passes': 0}, {'feed': math.nan}):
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
                self.assertEqual(lines[index-1], 'M4 S0')
                self.assertIn('F600 S200', line)
        for line, move in zip(motion, plan.job.moves):
            parts = dict((p[0], float(p[1:])) for p in line.split()[1:])
            self.assertEqual((parts['X'], parts['Y']), (move.x, move.y))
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

    def test_reference_diagnostics_have_no_gcode(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'blocked'
            config = Path(directory) / 'config.json'
            config.write_text(json.dumps({'machine': asdict(self.machine), 'isolation': asdict(self.settings)}))
            result = main(['isolate', '--input', str(ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr'),
                           '--config', str(config), '--output', str(output)])
            self.assertEqual(result, 2)
            self.assertFalse((output / 'isolation.gcode').exists())
            self.assertTrue((output / 'isolation.svg').exists())
            report = json.loads((output / 'report.json').read_text())
            self.assertFalse(report['gcode_exported'])
            self.assertGreater(report['inaccessible_boundary_mm'], 0)


if __name__ == '__main__':
    unittest.main()
