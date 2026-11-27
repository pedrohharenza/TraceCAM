"""GPU mesh preparation is testable without a graphics context."""
import json
from pathlib import Path
import unittest

try:
    import numpy as np
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union
    from tracecam.gpu import fill_mesh, line_mesh
    from tracecam.ui import painter_path, prepare
    AVAILABLE = True
except ImportError:
    AVAILABLE = False

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(AVAILABLE, 'GPU UI dependencies unavailable')
class GPUMeshTests(unittest.TestCase):
    def test_simplified_fill_preserves_thin_rings_gaps_and_source(self):
        from shapely.geometry import Point
        tolerance = .0005
        ring = Point(0, 0).buffer(1, quad_segs=512).difference(
            Point(0, 0).buffer(.99, quad_segs=512))
        geometry = ring.union(box(1.0002, -.01, 1.01, .01))
        original = geometry.wkb
        exact = fill_mesh(geometry)
        mesh = fill_mesh(geometry, simplify_tolerance=tolerance)
        self.assertLess(mesh.count, exact.count / 2)
        vertices = np.frombuffer(mesh.vertices, dtype=np.float32).reshape(-1, 3, 2).copy()
        vertices[:, :, 1] *= -1
        actual = unary_union([Polygon(triangle) for triangle in vertices])
        self.assertTrue(actual.is_valid)
        self.assertEqual(len(actual.geoms), 2)
        self.assertEqual(sum(len(p.interiors) for p in actual.geoms), 1)
        self.assertFalse(actual.covers(Point(0, 0)))
        self.assertFalse(actual.covers(Point(1.0001, 0)))
        self.assertLessEqual(geometry.boundary.hausdorff_distance(actual.boundary), tolerance + 1e-6)
        self.assertEqual(geometry.wkb, original)

    def test_line_detail_is_subpixel_and_preserves_separate_loops(self):
        import math
        from PySide6.QtGui import QPainterPath
        from shapely.geometry import LineString
        from tracecam.gpu import select_line_detail
        path = QPainterPath()
        originals = []
        for center in (0, 100):
            coords = [(center+10*math.cos(i*math.tau/1000), 10*math.sin(i*math.tau/1000))
                      for i in range(1000)]
            coords.append(coords[0])
            originals.append(LineString(coords))
            path.moveTo(*coords[0])
            for point in coords[1:]:
                path.lineTo(*point)
        original_count = path.elementCount()
        mesh = line_mesh(path, lod=True)
        self.assertTrue(mesh.levels)
        selected, index = select_line_detail(mesh, 3)
        self.assertGreater(index, 0)
        self.assertLess(selected.count, mesh.count/5)
        self.assertLessEqual(mesh.levels[index-1][0]*3, .5)
        self.assertIs(select_line_detail(mesh, 1000)[0], mesh)
        for tolerance, level in mesh.levels:
            segments = np.frombuffer(level.vertices, dtype=np.float32).reshape(-1, 6)[::6, :4]
            for segment in segments:
                self.assertLess(abs(segment[0]-segment[2]), 30)
            lines = unary_union([LineString(row.reshape(2, 2)) for row in segments])
            self.assertLessEqual(unary_union(originals).hausdorff_distance(lines), tolerance+0.00002)
        self.assertEqual(path.elementCount(), original_count)

    def test_partitioned_fill_preserves_holes_without_overlap(self):
        from shapely.geometry import Point, GeometryCollection, LineString
        from tracecam.gpu import _fill_parts
        ring = Point(0, 0).buffer(10, quad_segs=64).difference(Point(0, 0).buffer(9, quad_segs=64))
        geometry = ring.union(box(-12, -.05, 12, .05)).union(box(15, 0, 16, 1))
        original = geometry.wkb
        parts = list(_fill_parts(geometry, vertex_limit=32))
        self.assertGreater(len(parts), 2)
        self.assertLess(unary_union(parts).symmetric_difference(geometry).area, 1e-9)
        self.assertAlmostEqual(sum(part.area for part in parts), geometry.area, places=9)
        mixed = GeometryCollection([geometry, LineString([(30, 0), (31, 0)])])
        mesh = fill_mesh(mixed, vertex_limit=32)
        vertices = np.frombuffer(mesh.vertices, dtype=np.float32).reshape(-1, 3, 2).copy()
        vertices[:, :, 1] *= -1
        triangles = [Polygon(triangle) for triangle in vertices]
        self.assertLess(unary_union(triangles).symmetric_difference(geometry).area, 0.0001)
        self.assertAlmostEqual(sum(t.area for t in triangles), geometry.area, places=4)
        self.assertEqual(original, geometry.wkb)

    def test_fill_preserves_holes_and_disconnected_shapes(self):
        geometry = box(0, 0, 10, 10).difference(box(2, 2, 8, 8)).union(box(12, 1, 14, 3))
        original = geometry.wkb
        mesh = fill_mesh(geometry)
        vertices = np.frombuffer(mesh.vertices, dtype=np.float32).reshape(-1, 3, 2).copy()
        vertices[:, :, 1] *= -1
        triangles = [Polygon(triangle) for triangle in vertices]
        self.assertAlmostEqual(unary_union(triangles).symmetric_difference(geometry).area, 0)
        self.assertEqual(original, geometry.wkb)
        self.assertAlmostEqual(sum(triangle.area for triangle in triangles), geometry.area)

    def test_invalid_touching_shape_is_repaired_only_for_display(self):
        from shapely import make_valid
        geometry = Polygon([(0, 0), (2, 2), (2, 0), (0, 2), (0, 0)])
        original = geometry.wkb
        mesh = fill_mesh(geometry)
        vertices = np.frombuffer(mesh.vertices, dtype=np.float32).reshape(-1, 3, 2).copy()
        vertices[:, :, 1] *= -1
        actual = unary_union([Polygon(triangle) for triangle in vertices])
        self.assertAlmostEqual(actual.symmetric_difference(make_valid(geometry)).area, 0)
        self.assertEqual(original, geometry.wkb)

    def test_lines_do_not_connect_separate_subpaths(self):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.moveTo(1, 2)
        path.lineTo(3, 4)
        path.moveTo(20, 30)
        path.lineTo(40, 50)
        mesh = line_mesh(path)
        vertices = np.frombuffer(mesh.vertices, dtype=np.float32).reshape(-1, 6)
        self.assertEqual(mesh.count, 12)
        self.assertTrue(np.all(vertices[:6, :4] == [1, 2, 3, 4]))
        self.assertTrue(np.all(vertices[6:, :4] == [20, 30, 40, 50]))

    def test_gpu_preparation_keeps_exports_and_diagnostics_identical(self):
        config = json.loads((ROOT / 'examples/isolation.json').read_text())
        config['isolation']['board_width'] = 100
        config['isolation']['board_height'] = 100
        source = ROOT / 'tests/fixtures/copper-simple.gbr'
        cpu = prepare(source, config, 'isolation')
        gpu = prepare(source, config, 'isolation', gpu=True)
        self.assertNotIn('gpu_error', gpu)
        self.assertEqual(cpu['artifacts'], gpu['artifacts'])
        self.assertEqual(cpu['issues'], gpu['issues'])
        self.assertEqual(cpu['ready'], gpu['ready'])
        self.assertEqual(set(gpu['gpu_meshes']), set(cpu['layers']))

    def test_empty_geometry(self):
        self.assertEqual(fill_mesh(Polygon()).count, 0)
        self.assertEqual(line_mesh(painter_path(Polygon())).count, 0)
