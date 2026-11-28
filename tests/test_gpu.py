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
            segments = np.frombuffer(level.vertices, dtype=np.float32).reshape(-1, 4)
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
        vertices = np.frombuffer(mesh.vertices, dtype=np.float32).reshape(-1, 4)
        self.assertEqual(mesh.count, 2)
        np.testing.assert_array_equal(vertices, [[1, 2, 3, 4], [20, 30, 40, 50]])
        self.assertEqual(len(mesh.vertices), 2*16)

    def test_tiled_lines_preserve_segments_and_cull_conservatively(self):
        from collections import Counter
        from PySide6.QtCore import QRectF
        from tracecam.gpu import _segment_mesh, visible_tiles, mesh_bytes
        x = np.arange(40000, dtype=np.float32)
        segments = np.column_stack((x, x%13, x+.25, x%13+.5))
        segments[0] = [-10, 0, 50000, 0]  # crosses every region
        mesh = _segment_mesh(segments)
        self.assertTrue(mesh.tiles)
        self.assertFalse(mesh.vertices)  # no duplicate monolithic storage
        self.assertEqual(mesh_bytes(mesh), len(segments)*16)
        actual = np.concatenate([np.frombuffer(t.vertices, dtype=np.float32).reshape(-1, 4)
                                 for t in mesh.tiles])
        self.assertEqual(Counter(map(tuple, actual)), Counter(map(tuple, segments)))
        visible = visible_tiles(mesh, QRectF(19000, -.1, 1, 1))
        self.assertLess(sum(t.count for _, t in visible), mesh.count)
        self.assertTrue(any(np.any(np.all(np.frombuffer(t.vertices, dtype=np.float32).reshape(-1, 4)
                                         == segments[0], axis=1)) for _, t in visible))
        edge = _segment_mesh([[1, 0, 1, 10]])
        self.assertFalse(visible_tiles(edge, QRectF(1.1, 0, 1, 1)))
        self.assertTrue(visible_tiles(edge, QRectF(1.1, 0, 1, 1), margin=.2))

    def test_raster_cells_are_stable_across_pan_and_cover_negative_coordinates(self):
        from PySide6.QtCore import QRectF
        from tracecam.gpu import overview_cells
        first = overview_cells(QRectF(-10, -20, 300, 400), 2)
        second = overview_cells(QRectF(0, 0, 300, 400), 2)
        a = {(x, y): rect for x, y, rect in first}
        b = {(x, y): rect for x, y, rect in second}
        self.assertIn((-1, -1), a)
        self.assertTrue(a.keys() & b.keys())
        for key in a.keys() & b.keys():
            self.assertEqual(a[key], b[key])
        self.assertEqual(overview_cells(QRectF(), 2), [])
        # Exact edges should not request an unnecessary extra tile.
        self.assertEqual(len(overview_cells(QRectF(0, 0, 256, 256), 1)), 1)

    def test_overview_batches_light_tiles_with_one_shared_budget(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from PySide6.QtGui import QTransform
        from tracecam.gpu import GPUViewport, Mesh, TileResourceCache, PreviewFrameBudget
        now = [0.0]
        built = []
        painter = Mock()
        painter.worldTransform.return_value = QTransform()
        viewport = SimpleNamespace(
            overview_error='', pending_overview=None, overview_deadline=None, overview_segments=0,
            frame_budget=PreviewFrameBudget(), frame_started=None, backdrops={}, pending_backdrop=None,
            devicePixelRatioF=lambda: 1, width=lambda: 1024, height=lambda: 256,
            overviews=TileResourceCache(256*1024*1024), render_stats={'overview_hits': 0},
            draw_overview_tile=Mock(), request_overview_update=Mock(), update=Mock())
        mesh = Mesh(b'', 0, (0, 0, 1024, 256), True)
        def build(*args):
            built.append(args[2])
            now[0] += .0028
            return object()
        viewport.build_overview_tile = build
        with patch('tracecam.gpu.time.perf_counter', side_effect=lambda: now[0]):
            GPUViewport.overview(viewport, mesh, 'layer1', painter, '#ff0000', 2, 1)
            self.assertEqual(len(built), 3)  # several cheap tiles, then yield
            GPUViewport.overview(viewport, mesh, 'layer2', painter, '#ff0000', 2, 1)
            self.assertEqual(len(built), 3)  # another layer cannot reset the budget
            GPUViewport.finish_overview_update(viewport)
            GPUViewport.overview(viewport, mesh, 'layer2', painter, '#ff0000', 2, 1)
            self.assertEqual(len(built), 6)
            GPUViewport.finish_overview_update(viewport)
            def segments(*args):
                built.append(args[2])
                viewport.overview_segments += 16384
                return object()
            viewport.build_overview_tile = segments
            GPUViewport.overview(viewport, mesh, 'layer1', painter, '#ff0000', 2, 1)
            self.assertEqual(len(built), 10)  # no fixed segment cap; time is the limit
            self.assertEqual(viewport.overview_segments, 65536)
            GPUViewport.finish_overview_update(viewport)
            viewport.build_overview_tile = Mock(return_value=None)
            GPUViewport.overview(viewport, mesh, 'layer1', painter, '#ff0000', 2, 1)
            viewport.build_overview_tile.assert_called_once()  # resume partial tile next update

    def test_preview_budget_adapts_with_hysteresis_and_bounds(self):
        from tracecam.gpu import PreviewFrameBudget
        budget = PreviewFrameBudget()
        self.assertEqual(budget.seconds, .008)
        budget.observe(.010)
        budget.observe(.010)
        self.assertEqual(budget.seconds, .008)
        budget.observe(.010)
        self.assertAlmostEqual(budget.seconds, .0085)
        budget.observe(.022)
        self.assertLess(budget.seconds, .008)
        for _ in range(100):
            budget.observe(.100)
        self.assertEqual(budget.seconds, .001)
        for _ in range(100):
            budget.observe(.005)
        self.assertEqual(budget.seconds, .012)
        budget.observe(.016)
        self.assertEqual(budget.seconds, .012)

    def test_zoom_fallback_uses_matching_tiles_without_overlapping_coverage(self):
        from PySide6.QtCore import QRectF
        from shapely.geometry import box
        from shapely.ops import unary_union
        from tracecam.gpu import TileResourceCache, cached_overview_fragments
        cache = TileResourceCache(100)
        base = ('exposure', 2, '#ff0000', 2, 1)
        older = ('exposure', 0, '#ff0000', 2, 1)
        closer = ('exposure', 1, '#ff0000', 2, 1)
        cache.put((older, 0, 0), 'old-left', 1)
        cache.put((older, 1, 0), 'old-right', 1)
        cache.put((closer, 0, 0), 'closer', 1)
        for wrong in (('other-layer', 1, '#ff0000', 2, 1), ('exposure', 1, '#00ff00', 2, 1),
                      ('exposure', 1, '#ff0000', 3, 1), ('exposure', 1, '#ff0000', 2, 2)):
            cache.put((wrong, 0, 0), 'wrong', 1)
        fragments = cached_overview_fragments(cache, base, QRectF(0, 0, 512, 256))
        self.assertEqual(fragments[0][0], 'closer')
        self.assertNotIn('wrong', [fragment[0] for fragment in fragments])
        regions = [box(r.left(), r.top(), r.right(), r.bottom()) for _, _, _, r in fragments]
        self.assertAlmostEqual(sum(r.area for r in regions), 512*256)
        self.assertAlmostEqual(unary_union(regions).area, 512*256)  # no double blend
        # Zooming out can use higher-resolution cached tiles too.
        out = ('exposure', -1, '#ff0000', 2, 1)
        self.assertTrue(cached_overview_fragments(cache, out, QRectF(0, 0, 128, 128)))
        cache.clear()
        self.assertEqual(cached_overview_fragments(cache, base, QRectF(0, 0, 512, 256)), [])

    def test_protected_overview_survives_detail_eviction_and_fills_only_gaps(self):
        from PySide6.QtCore import QRectF
        from tracecam.gpu import TileResourceCache, cached_overview_fragments
        detail, protected = TileResourceCache(1), TileResourceCache(16)
        base = ('layer', 1, '#ff0000', 2, 1)
        coarse = ('layer', 0, '#ff0000', 2, 1)
        sharp = ('layer', 2, '#ff0000', 2, 1)
        protected.put((coarse, 0, 0), 'board', 1)
        detail.put((sharp, 0, 0), 'detail', 1)
        rect = QRectF(0, 0, 256, 256)
        fragments = cached_overview_fragments(detail, base, rect, protected)
        self.assertEqual(fragments[0][0], 'detail')
        self.assertIn('board', [f[0] for f in fragments])
        self.assertAlmostEqual(sum(f[3].width()*f[3].height() for f in fragments), 256*256)
        detail.clear()
        fragments = cached_overview_fragments(detail, base, rect, protected)
        self.assertEqual(len(fragments), 1)
        self.assertEqual(fragments[0][0], 'board')
        self.assertEqual(fragments[0][3], rect)
        # Even a matching zoom must reuse protected coverage after detail eviction.
        self.assertTrue(cached_overview_fragments(detail, coarse, rect, protected))

    def test_resource_cache_evicts_lru_and_releases_resources(self):
        from tracecam.gpu import ResourceCache
        disposed = []
        cache = ResourceCache(10, disposed.append)
        cache.put('a', 'first', 4)
        cache.put('b', 'second', 4)
        self.assertEqual(cache.get('a'), 'first')
        cache.put('c', 'third', 4)
        self.assertEqual(disposed, ['second'])
        self.assertIsNone(cache.get('b'))
        self.assertEqual(cache.bytes, 8)
        self.assertFalse(cache.put('big', 'oversized', 11))
        cache.clear()
        self.assertEqual(set(disposed), {'first', 'second', 'third'})
        self.assertEqual(cache.bytes, 0)

    def test_tile_index_tracks_replacement_eviction_and_clear(self):
        from tracecam.gpu import TileResourceCache
        cache = TileResourceCache(2)
        base = ('layer', 0, 'red', 2, 1)
        other = ('layer', 1, 'red', 2, 1)
        style = ('layer', 'red', 2, 1)
        cache.put((base, 0, 0), 'first', 1)
        cache.put((base, 0, 0), 'replacement', 1)
        self.assertEqual(cache.grids[style][0], {(0, 0)})
        cache.put((other, 0, 0), 'other', 1)
        self.assertFalse(cache.put((base, 9, 9), 'oversized', 3))
        self.assertNotIn((9, 9), cache.grids[style][0])
        cache.put((other, 1, 0), 'new', 1)
        self.assertNotIn(0, cache.grids[style])
        cache.clear()
        self.assertEqual(cache.grids, {})
        self.assertEqual(cache.bytes, 0)

    def test_tile_lookup_handles_negative_edges_and_extreme_zoom_out(self):
        from PySide6.QtCore import QRectF
        from tracecam.gpu import TileResourceCache
        cache = TileResourceCache(10)
        base = ('layer', 0, 'red', 2, 1)
        for column in (-2, -1, 0, 1):
            cache.put((base, column, -1), column, 1)
        self.assertEqual([entry[1] for entry in cache.overlapping(base, QRectF(-256, -256, 256, 256))], [-1])
        self.assertEqual(list(cache.overlapping(base, QRectF())), [])
        self.assertEqual(len(list(cache.overlapping(base, QRectF(-1e9, -1e9, 2e9, 2e9)))), 4)

    def test_fallback_stops_after_nearest_level_covers_region(self):
        from unittest.mock import patch
        from PySide6.QtCore import QRectF
        from tracecam.gpu import TileResourceCache, cached_overview_fragments
        cache, protected = TileResourceCache(10000), TileResourceCache(1)
        target = ('layer', 2, 'red', 2, 1)
        near = ('layer', 1, 'red', 2, 1)
        far = ('layer', 0, 'red', 2, 1)
        cache.put((near, 0, 0), 'near', 1)
        for column in range(2000):
            cache.put((far, column, 0), 'far', 1)
        protected.put((far, 0, 0), 'board', 1)
        order = list(cache.entries)
        with patch.object(cache, 'overlapping', wraps=cache.overlapping) as lookup, \
                patch.object(protected, 'overlapping', side_effect=AssertionError('Unneeded backdrop lookup')):
            fragments = cached_overview_fragments(cache, target, QRectF(0, 0, 100, 100), protected)
        self.assertEqual([f[0] for f in fragments], ['near'])
        lookup.assert_called_once()
        self.assertEqual(lookup.call_args.args[0], near)
        self.assertEqual(list(cache.entries), order[1:]+order[:1])

    def test_indexed_fallback_matches_exhaustive_coverage(self):
        import random
        from PySide6.QtCore import QRectF
        from shapely.geometry import box
        from shapely.ops import unary_union
        from tracecam.gpu import TileResourceCache, cached_overview_fragments
        rng = random.Random(7)
        cache, protected = TileResourceCache(1000), TileResourceCache(1000)
        target = ('layer', 2, 'red', 2, 1)
        for source, buckets in ((cache, (-2, 0, 1, 3, 4)), (protected, (-3,))):
            for bucket in buckets:
                for row in range(-3, 4):
                    for column in range(-3, 4):
                        if rng.random() < .6:
                            base = ('layer', bucket, 'red', 2, 1)
                            key = (base, column, row)
                            source.put(key, key, 1)
        rect = QRectF(-350, -220, 730, 480)
        expected, covered = {}, box(0, 0, 0, 0)
        candidates = []
        for source, is_protected in ((cache, False), (protected, True)):
            for key, bitmap in source.items():
                base, column, row = key
                size = 256/1.25**base[1]
                shape = box(column*size, row*size, (column+1)*size, (row+1)*size)
                candidates.append((float('inf') if is_protected else abs(base[1]-2), -base[1], bitmap, shape))
        for _, _, bitmap, shape in sorted(candidates, key=lambda c: c[:2]):
            region = shape.intersection(box(rect.left(), rect.top(), rect.right(), rect.bottom())).difference(covered)
            if region.area:
                expected[bitmap] = region
                covered = covered.union(region)
        actual = {}
        fragments = cached_overview_fragments(cache, target, rect, protected)
        for bitmap, _, _, region in fragments:
            actual.setdefault(bitmap, []).append(box(region.left(), region.top(), region.right(), region.bottom()))
        self.assertEqual(actual.keys(), expected.keys())
        for bitmap, regions in actual.items():
            self.assertLess(unary_union(regions).symmetric_difference(expected[bitmap]).area, 1e-7)
        self.assertAlmostEqual(sum(r.width()*r.height() for _, _, _, r in fragments), covered.area)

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
