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
