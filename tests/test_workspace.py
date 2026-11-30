"""Multi-layer alignment, mask machining, and self-contained project regressions."""
import os
import math
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from shapely.geometry import box, Polygon, MultiLineString, MultiPolygon
    from tracecam.workspace import SourceLayer, MaskSettings, aligned_layers, generate_mask, board_profile
    from tracecam.core import Machine, Travel, Expose
    from tracecam.ui import DEFAULTS, MainWindow, prepare_workspace
    from tracecam.project import save_project, load_project
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


def gerber(function, flashes, polarity='Positive', size=2):
    return (f'%TF.FileFunction,{function}*%\n%TF.FilePolarity,{polarity}*%\n'
            '%FSLAX46Y46*%\n%MOMM*%\n' + f'%ADD10R,{size}X{size}*%\n%LPD*%\nG01*\nD10*\n' +
            ''.join(f'X{round(x*1e6)}Y{round(y*1e6)}D03*\n' for x, y in flashes) + 'M02*\n').encode()


@unittest.skipUnless(AVAILABLE, 'requires UI dependencies')
class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.sources = [SourceLayer.read('copper.gbr', gerber('Copper,L1,Top', [(10, -5), (14, -5)], size=3)),
                        SourceLayer.read('mask.gbr', gerber('Soldermask,Top', [(10, -5), (14, -5)], 'Negative'))]
        self.anchor = (8.5, -6.5)
        self.machine = Machine(**{**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .1})
        self.settings = MaskSettings(hatch_spacing=.05)

    def test_one_offset_keeps_different_layer_bounds_aligned(self):
        artworks = aligned_layers(self.sources, self.anchor, (5, 5))
        self.assertEqual(artworks[0].geometry.bounds, (5, 5, 12, 8))
        self.assertEqual(artworks[1].geometry.bounds, (5.5, 5.5, 11.5, 7.5))
        self.assertEqual(artworks[0].translation, artworks[1].translation)

    def test_negative_file_polarity_clears_openings_not_surrounding_mask(self):
        artwork = aligned_layers(self.sources, self.anchor, (5, 5))[1]
        job, openings, footprint, warnings = generate_mask(artwork, self.machine, self.settings)
        self.assertTrue(openings.equals(artwork.geometry))
        self.assertLess(footprint.difference(openings).area, 1e-8)
        self.assertGreater(footprint.area / openings.area, .98)
        self.assertEqual(job.title, 'mask-removal')
        self.assertTrue(any(isinstance(m, Travel) for m in job.moves))

    def test_holes_and_disconnected_openings_are_not_bridged_with_laser_on(self):
        artwork = self.sources[1].artwork
        geometry = box(5, 5, 8, 8).difference(box(6, 6, 7, 7)).union(box(12, 10, 12.4, 10.4))
        artwork = replace(artwork, geometry=geometry)
        for angle in (0, 37, 90):
            job, openings, footprint, _ = generate_mask(artwork, self.machine, replace(self.settings, hatch_angle=angle))
            self.assertLess(footprint.difference(openings).area, 1e-8)
            self.assertGreater(footprint.intersection(box(12, 10, 12.4, 10.4)).area, .1)
            self.assertTrue(any(isinstance(m, Expose) for m in job.moves))

    def test_material_polarity_requires_board_profile(self):
        artwork = replace(self.sources[1].artwork, geometry=box(5, 5, 10, 10).difference(box(6, 6, 7, 7)),
                          file_polarity='Positive')
        with self.assertRaisesRegex(ValueError, 'boundary layer'):
            generate_mask(artwork, self.machine, self.settings, inverted=True)
        _, openings, _, _ = generate_mask(artwork, self.machine, self.settings, box(5, 5, 10, 10), inverted=True)
        self.assertTrue(openings.equals(box(6, 6, 7, 7)))

    def test_complete_opening_order_preserves_paths_and_repetitions(self):
        # The narrow neck disappears under compensation. Both lobes must still
        # finish together, including outlines, before the unrelated opening.
        split = box(5, 5, 7, 7).union(box(9, 5, 11, 7)).union(box(7, 5.98, 9, 6.02))
        holed = box(6, 10, 10, 14).difference(box(7, 11, 9, 13))
        geometry = MultiPolygon([split, holed])
        boundary = box(4, 4, 15, 16)
        for inverted in (False, True):
            for angle in (0, 37, 90):
                for finish in (False, True):
                    with self.subTest(inverted=inverted, angle=angle, finish=finish):
                        settings = replace(self.settings, hatch_angle=angle, finish_outline=finish,
                                           passes=2, power_x=100, power_y=200, feed_x=300, feed_y=500)
                        artwork = replace(self.sources[1].artwork,
                                          geometry=boundary.difference(geometry) if inverted else geometry)
                        job, openings, footprint, _ = generate_mask(
                            artwork, self.machine, settings, boundary, inverted=inverted)
                        expected = []
                        for opening in openings.geoms:
                            single, _, _, _ = generate_mask(replace(artwork, geometry=opening),
                                                           self.machine, settings, inverted=False)
                            expected.extend(single.moves)
                            paths = []
                            for move in single.moves:
                                if isinstance(move, Travel):
                                    paths.append([])
                                paths[-1].append(move)
                            # Repetition remains per path, including each outline.
                            normalized = [[replace(m, feed=None) if isinstance(m, Travel) else m
                                           for m in path] for path in paths]
                            self.assertEqual(normalized[::2], normalized[1::2])
                            closed = [path for path in paths
                                      if (path[0].x, path[0].y) == (path[-1].x, path[-1].y)]
                            self.assertEqual(len(closed), 4 if finish else 0)
                        self.assertEqual(job.moves, tuple(expected))
                        self.assertLess(footprint.difference(openings).area, 1e-8)

    def test_compensation_skips_small_opening_without_losing_other_group(self):
        geometry = MultiPolygon([box(5, 5, 5.01, 5.01), box(8, 8, 10, 10)])
        artwork = replace(self.sources[1].artwork, geometry=geometry)
        job, _, _, warnings = generate_mask(artwork, self.machine, self.settings, inverted=False)
        single, _, _, _ = generate_mask(replace(artwork, geometry=geometry.geoms[1]),
                                       self.machine, self.settings, inverted=False)
        self.assertEqual(job.moves, single.moves)
        self.assertTrue(any('1 opening(s)' in warning for warning in warnings))

    def test_unidirectional_hatch_and_controlled_laser_off_returns(self):
        from tracecam.export import gcode, fmt
        geometry = box(5, 5, 8, 8).difference(box(6, 6, 7, 7)).union(box(12, 5, 14, 7))
        boundary = box(4, 4, 15, 9)
        for inverted in (False, True):
            for angle in (0, 37, 90, 180, -45):
                for mode in ('M3', 'M4'):
                    with self.subTest(inverted=inverted, angle=angle, mode=mode):
                        artwork = replace(self.sources[1].artwork,
                                          geometry=boundary.difference(geometry) if inverted else geometry)
                        settings = replace(self.settings, hatch_spacing=.3, hatch_angle=angle,
                                           finish_outline=False, passes=2, travel_feed=123.5)
                        job, _, _, _ = generate_mask(artwork, replace(self.machine, laser_mode=mode),
                                                     settings, boundary, inverted=inverted, include_footprint=False)
                        previous = None
                        for move in job.moves:
                            if isinstance(move, Expose):
                                dx, dy = move.x-previous.x, move.y-previous.y
                                self.assertGreater(dx*math.cos(math.radians(angle)) +
                                                   dy*math.sin(math.radians(angle)), 0)
                            previous = move
                        travel = [m for m in job.moves if isinstance(m, Travel)]
                        self.assertEqual(sum(m.feed is None for m in travel), 2)
                        self.assertTrue(all(m.feed == 123.5 for m in travel if m.feed is not None))
                        lines = gcode(job).splitlines()
                        motions = [(i, line) for i, line in enumerate(lines) if line.startswith(('G0 ', 'G1 '))]
                        self.assertEqual(len(motions), len(job.moves))
                        for move, (i, line) in zip(job.moves, motions):
                            if isinstance(move, Travel):
                                self.assertEqual(lines[i-1], 'M5')
                                self.assertTrue(line.endswith(' S0'))
                                self.assertTrue(line.startswith('G0 ' if move.feed is None else 'G1 '))
                                if move.feed is not None:
                                    self.assertIn(' F123.5 ', line)
                            else:
                                self.assertEqual(lines[i-1], f'{mode} S0')
                                self.assertIn(f' F{fmt(move.feed)} S{fmt(move.power)}', line)

    def test_cooling_speed_validation_and_legacy_default(self):
        from tracecam.core import MotionJob, validate_moves
        self.assertEqual(MaskSettings().travel_feed, 600)
        for value in (0, -1, True, float('nan'), float('inf'), .000001):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    replace(self.settings, travel_feed=value)
                with self.assertRaises(ValueError):
                    validate_moves(MotionJob(self.machine, (Travel(5, 5, value),), 1))

    def test_automatic_overlap_uses_spot_axes_without_changing_outline(self):
        artwork = replace(self.sources[1].artwork, geometry=box(5, 5, 8, 8))
        for angle, radius in ((0, .1), (90, .05)):
            settings = replace(self.settings, hatch_angle=angle, hatch_spacing=.2)
            with patch('tracecam.workspace.trim_hatch_to_outline', side_effect=lambda paths, *args: paths):
                baseline, _, before, _ = generate_mask(artwork, self.machine, settings, inverted=False)
            job, _, after, _ = generate_mask(artwork, self.machine, settings, inverted=False)
            old_start, old_end = baseline.moves[:2]
            new_start, new_end = job.moves[:2]
            shortening = math.hypot(new_start.x-old_start.x, new_start.y-old_start.y)
            self.assertAlmostEqual(shortening, radius, delta=.003)
            self.assertLess(math.hypot(new_end.x-new_start.x, new_end.y-new_start.y),
                            math.hypot(old_end.x-old_start.x, old_end.y-old_start.y))
            self.assertLess(before.difference(after.buffer(.001)).area, 1e-10)
            # Finishing directed segments are unchanged; its start may rotate
            # because the final hatch endpoint has moved.
            last_travel = max(i for i, m in enumerate(job.moves) if isinstance(m, Travel))
            old_last = max(i for i, m in enumerate(baseline.moves) if isinstance(m, Travel))
            def edges(moves):
                return sorted((a.x, a.y, b.x, b.y, b.feed, b.power)
                              for a, b in zip(moves, moves[1:]))
            self.assertEqual(edges(job.moves[last_travel:]), edges(baseline.moves[old_last:]))
            with patch('tracecam.workspace.trim_hatch_to_outline', side_effect=AssertionError('outline disabled')):
                generate_mask(artwork, self.machine, replace(settings, finish_outline=False), inverted=False)

    def test_automatic_overlap_preserves_coverage_for_irregular_and_small_openings(self):
        shapes = [box(5, 5, 8, 8).difference(box(6, 6, 7, 7)),
                  Polygon([(5, 5), (9, 5), (7, 6), (9, 9), (5, 8)]),
                  box(5, 5, 5.3, 5.2),
                  box(5, 5, 7, 7).union(box(9, 5, 11, 7)).union(box(7, 5.98, 9, 6.02))]
        boundary = box(4, 4, 12, 10)
        for shape in shapes:
            for angle in (0, 37, 90):
                for inverted in (False, True):
                    with self.subTest(shape=shape.wkt, angle=angle, inverted=inverted):
                        artwork = replace(self.sources[1].artwork,
                                          geometry=boundary.difference(shape) if inverted else shape)
                        settings = replace(self.settings, hatch_angle=angle, hatch_spacing=.1)
                        with patch('tracecam.workspace.trim_hatch_to_outline', side_effect=lambda paths, *args: paths):
                            baseline, _, before, _ = generate_mask(artwork, self.machine, settings,
                                                                  boundary, inverted=inverted)
                        job, openings, after, _ = generate_mask(artwork, self.machine, settings,
                                                              boundary, inverted=inverted)
                        self.assertLess(before.difference(after.buffer(.001)).area, 1e-10)
                        self.assertLess(after.difference(openings).area, 1e-8)
                        self.assertTrue(job.moves)

    def test_rounded_pad_trimming_uses_neighbors_without_losing_combined_coverage(self):
        from shapely.affinity import scale
        from shapely.geometry import LineString
        from shapely.ops import unary_union
        from tracecam.workspace import clearing_hatch, trim_hatch_to_outline, line_parts
        region = box(5.5, 5.5, 8.5, 8.5).buffer(.5)
        outlines = tuple(line_parts(region.boundary))
        for angle in (0, 90):
            for spacing in (.1, .35):
                with self.subTest(angle=angle, spacing=spacing):
                    paths = tuple(clearing_hatch(region, replace(self.settings, hatch_angle=angle,
                                                               hatch_spacing=spacing)))
                    trimmed = tuple(trim_hatch_to_outline(paths, outlines, region, .1, .2))
                    def footprint(fill):
                        rounded = [LineString([(round(x, 4), round(y, 4)) for x, y in p.coords])
                                   for p in (*fill, *outlines)]
                        return scale(unary_union(rounded), xfact=10, yfact=5, origin=(0, 0)).buffer(1)
                    self.assertLess(scale(footprint(paths), xfact=.1, yfact=.2, origin=(0, 0)).difference(
                        scale(footprint(trimmed), xfact=.1, yfact=.2, origin=(0, 0)).buffer(.001)).area, 1e-10)
                    self.assertEqual(trimmed, tuple(trim_hatch_to_outline(paths, outlines, region, .1, .2)))
                    if angle == 90 and spacing == .1:
                        # Second line from the curved edge can shorten further
                        # when its neighbors contribute, unlike the old check.
                        path = paths[1]
                        alone = tuple(trim_hatch_to_outline((path,), outlines, region, .1, .2))
                        joint = [p for p in trimmed if abs(p.coords[0][0]-path.coords[0][0]) < .0001]
                        self.assertEqual(len(joint), 1)
                        self.assertGreater(alone[0].length-joint[0].length, .1)

    def test_outermost_hatch_on_saved_rounded_pad_is_shortened(self):
        from shapely import from_wkt
        shape = from_wkt((Path(__file__).parent / 'fixtures/rounded-pad.wkt').read_text())
        artwork = replace(self.sources[1].artwork, geometry=shape)
        machine = replace(self.machine, laser_spot_x=.04, laser_spot_y=.08)
        settings = replace(self.settings, hatch_angle=90, hatch_spacing=.04)
        with patch('tracecam.workspace.trim_hatch_to_outline', side_effect=lambda paths, *args: paths):
            baseline, _, before, _ = generate_mask(artwork, machine, settings, inverted=False)
        job, _, after, _ = generate_mask(artwork, machine, settings, inverted=False)
        def hatch_lines(job):
            paths = []
            for m in job.moves:
                if isinstance(m, Travel):
                    paths.append([])
                paths[-1].append((m.x, m.y))
            return [p for p in paths if len(p) == 2]
        original = min(hatch_lines(baseline), key=lambda p: p[0][0])
        current = min(hatch_lines(job), key=lambda p: p[0][0])
        self.assertEqual(original[0][0], current[0][0])
        self.assertGreater(current[0][1]-original[0][1], .03)
        self.assertGreater(original[1][1]-current[1][1], .03)
        # Approximation slivers may change, but nothing farther than 1 micron
        # from the final modeled footprint may be lost.
        self.assertLess(before.difference(after.buffer(.001)).area, 1e-10)

    def test_outline_start_maximizes_cooling_travel_and_preserves_directed_edges(self):
        from collections import Counter
        geometry = box(5, 5, 9, 9).difference(box(6, 6, 7, 7)).union(box(11, 5, 13, 7))
        boundary = box(4, 4, 14, 10)
        def paths(job):
            result = []
            for move in job.moves:
                if isinstance(move, Travel):
                    result.append([])
                result[-1].append(move)
            return result
        def edges(path):
            return Counter((a.x, a.y, b.x, b.y, b.feed, b.power)
                           for a, b in zip(path, path[1:]))
        for inverted in (False, True):
            settings = replace(self.settings, hatch_spacing=.2, passes=2,
                               power_x=100, power_y=200, feed_x=300, feed_y=500, travel_feed=123)
            artwork = replace(self.sources[1].artwork,
                              geometry=boundary.difference(geometry) if inverted else geometry)
            with patch('tracecam.workspace.outline_start_after', side_effect=lambda coords, previous: coords):
                original, _, _, _ = generate_mask(artwork, self.machine, settings, boundary, inverted=inverted)
            job, _, _, _ = generate_mask(artwork, self.machine, settings, boundary, inverted=inverted)
            actual, before = paths(job), paths(original)
            self.assertEqual(len(actual), len(before))
            changed = 0
            for index, (path, old) in enumerate(zip(actual, before)):
                self.assertEqual(edges(path), edges(old))
                self.assertEqual(path[0].feed, old[0].feed)
                if index % 2:
                    self.assertEqual([replace(path[0], feed=None), *path[1:]],
                                     [replace(actual[index-1][0], feed=None), *actual[index-1][1:]])
                elif len(path) > 2:
                    previous = actual[index-1][-1]
                    distances = [(p.x-previous.x)**2 + (p.y-previous.y)**2 for p in path]
                    self.assertEqual(distances[0], max(distances))
                    self.assertEqual(path[0].feed, 123)
                    changed += (path[0].x, path[0].y) != (old[0].x, old[0].y)
            self.assertGreater(changed, 0)

    def test_outline_start_handles_ties_and_open_paths(self):
        from tracecam.workspace import outline_start_after
        ring = [(0, 0), (2, 0), (2, 2), (0, 2), (0, 0)]
        self.assertEqual(outline_start_after(ring, (1, 1)), ring)
        self.assertEqual(outline_start_after(ring, (0, 0)),
                         [(2, 2), (0, 2), (0, 0), (2, 0), (2, 2)])
        self.assertEqual(outline_start_after(ring[:-1], (0, 0)), ring[:-1])

    def test_overlap_trimming_preserves_even_circular_hatch_spacing(self):
        from shapely.geometry import Point
        boundary = box(4, 4, 10, 10)
        opening = Point(7, 7).buffer(1, quad_segs=64)
        machine = replace(self.machine, laser_spot_x=.04, laser_spot_y=.08)
        def hatch(job):
            paths = []
            for move in job.moves:
                if isinstance(move, Travel):
                    paths.append([])
                paths[-1].append((move.x, move.y))
            return [p for p in paths if len(p) == 2]
        for inverted in (False, True):
            for angle in (0, 37, 90):
                for spacing in (.02, .04):
                    with self.subTest(inverted=inverted, angle=angle, spacing=spacing):
                        artwork = replace(self.sources[1].artwork,
                                          geometry=boundary.difference(opening) if inverted else opening)
                        settings = replace(self.settings, hatch_angle=angle, hatch_spacing=spacing)
                        with patch('tracecam.workspace.trim_hatch_to_outline', side_effect=lambda paths, *args: paths):
                            before, *_ = generate_mask(artwork, machine, settings, boundary,
                                                       inverted=inverted, include_footprint=False)
                        after, *_ = generate_mask(artwork, machine, settings, boundary,
                                                  inverted=inverted, include_footprint=False)
                        original, trimmed = hatch(before), hatch(after)
                        self.assertGreater(len(original), 20)
                        self.assertGreater(len(trimmed), 20)
                        nx, ny = -math.sin(math.radians(angle)), math.cos(math.radians(angle))
                        def position(path):
                            return sum(x*nx+y*ny for x, y in path)/2
                        positions = []
                        for new in trimmed:
                            old = min(original, key=lambda p: abs(position(p)-position(new)))
                            self.assertNotEqual(new[0], new[1])
                            self.assertAlmostEqual(position(old), position(new), delta=.00015)
                            positions.append(position(new))
                        gaps = [abs(b-a) for a, b in zip(positions, positions[1:])]
                        self.assertLess(max(gaps)-min(gaps), .0003)

    def test_border_hatches_removed_only_when_coverage_allows(self):
        from shapely.geometry import Point, LineString
        from shapely.affinity import scale
        from shapely.ops import unary_union
        from tracecam.workspace import trim_hatch_to_outline
        region = Point(1, 1).buffer(.4, quad_segs=64)
        outlines = [LineString(region.exterior.coords)]
        def footprint(paths):
            normalized = scale(unary_union(paths + outlines), 50, 25, origin=(0, 0))
            return scale(normalized.buffer(1), .02, .04, origin=(0, 0))
        guide = scale(scale(region, 50, 25, origin=(0, 0)).buffer(-.945),
                      .02, .04, origin=(0, 0))
        for spacing in (.01, .02, .04, .06):
            with self.subTest(spacing=spacing):
                paths = [region.intersection(LineString([(x, 0), (x, 2)]))
                         for x in (.6+(i+.5)*spacing for i in range(int(.8/spacing)))]
                result = list(trim_hatch_to_outline(paths, outlines, region, .02, .04))
                self.assertLess(footprint(paths).difference(footprint(result).buffer(.001)).area, 1e-10)
                retained = {round(p.coords[0][0], 4): p for p in result}
                removed = []
                for original in paths:
                    current = retained.get(round(original.coords[0][0], 4))
                    if current is None:
                        removed.append(original)
                        self.assertTrue(original.intersection(guide).is_empty)
                    else:
                        self.assertGreater(current.length, .0001)
                        self.assertLessEqual(current.length, original.length + .0002)
                if spacing <= .02:
                    self.assertGreater(len(removed), 0)
                else:
                    # Wider spacing needs the border burns to avoid gaps.
                    self.assertEqual(len(removed), 0)
        # An isolated border line cannot be dropped, but can be shortened
        # according to its residual coverage even though it misses the guide.
        border = region.intersection(LineString([(.61, 0), (.61, 2)]))
        self.assertTrue(border.intersection(guide).is_empty)
        retained = list(trim_hatch_to_outline([border], outlines, region, .02, .04))
        self.assertEqual(len(retained), 1)
        self.assertLess(retained[0].length, border.length - .02)
        self.assertLess(footprint([border]).difference(footprint(retained).buffer(.001)).area, 1e-10)

    def test_hatch_threshold_tolerance_preserves_centering_and_bounds(self):
        from tracecam.gerber import TOLERANCE
        machine = replace(self.machine, laser_spot_x=.1, laser_spot_y=.1)
        inset = (.05 + TOLERANCE + .0001) / math.cos(math.pi/64)
        for spacing in (.05, .001):
            allowance = min(.0001, spacing * .01)
            for excess, expected in ((-allowance/2, 4), (allowance/2, 4), (allowance*2, 5)):
                for angle in (0, 90):
                    with self.subTest(spacing=spacing, excess=excess, angle=angle):
                        span = 4 * spacing + excess + 2 * inset
                        geometry = box(5, 5, 5 + span, 5 + span)
                        artwork = replace(self.sources[1].artwork, geometry=geometry)
                        settings = replace(self.settings, hatch_spacing=spacing,
                                           hatch_angle=angle, finish_outline=False)
                        job, openings, footprint, _ = generate_mask(artwork, machine, settings)
                        starts = [m for m in job.moves if isinstance(m, Travel)]
                        self.assertEqual(len(starts), expected)
                        positions = sorted(m.y if angle == 0 else m.x for m in starts)
                        self.assertAlmostEqual((positions[0] + positions[-1])/2,
                                               5 + span/2, delta=.0001)
                        self.assertTrue(openings.equals(geometry))
                        self.assertLess(footprint.difference(geometry).area, 1e-8)

    def test_unknown_type_is_valid_artwork_for_clearing(self):
        artwork = replace(self.sources[1].artwork, file_function=())
        artwork = replace(artwork, geometry=box(5, 5, 7, 7))
        job, _, _, _ = generate_mask(artwork, self.machine, self.settings, inverted=False)
        tagged, _, _, _ = generate_mask(replace(artwork, file_function=('Soldermask', 'Top'), file_polarity='Positive'),
                                       self.machine, self.settings, inverted=False)
        self.assertEqual(job.moves, tagged.moves)

    def test_inverted_clearing_uses_explicit_boundary_regardless_of_roles(self):
        source = SourceLayer.read('generic.gbr', gerber('Legend,Top', [(10, 10)], size=1))
        boundary = SourceLayer.read('another.gbr', gerber('Copper,L1,Top', [(10, 10)], size=4))
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .2},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1, 'interpretation': 'Mask material'}}
        with self.assertRaisesRegex(ValueError, 'boundary layer'):
            prepare_workspace([source, boundary], (8, 8), 0, config, 'inverted')
        result = prepare_workspace([source, boundary], (8, 8), 0, config, 'inverted', boundary_index=1)
        relabeled = [replace(source, role='mask', artwork=replace(source.artwork, file_function=('Soldermask', 'Top'))),
                     replace(boundary, role='reference')]
        same = prepare_workspace(relabeled, (8, 8), 0, config, 'inverted', boundary_index=1)
        self.assertEqual(result['artifacts']['inverted-clearing.gcode'], same['artifacts']['inverted-clearing.gcode'])
        self.assertIn('Board', result['layers'])

    def test_boundary_selection_is_saved_and_not_inferred_from_metadata(self):
        import time
        window = MainWindow()
        try:
            sources = [replace(self.sources[0], role='profile'), self.sources[1]]
            window.install_sources(sources)
            self.assertEqual(window.boundary_index, -1)
            self.assertEqual(window.source_anchor, self.anchor)
            window.mode.setCurrentText('Inverted clearing')
            window.source_selector.setCurrentIndex(1)
            window.boundary_selector.setCurrentIndex(1)
            self.assertEqual(window.boundary_index, 0)
            self.assertEqual(window.config()['mask']['interpretation'], 'Mask material')
            with tempfile.TemporaryDirectory() as folder:
                filename = str(Path(folder) / 'boundary.tracecam')
                with patch('tracecam.ui.QFileDialog.getSaveFileName', return_value=(filename, '')):
                    window.save_project()
                deadline = time.monotonic() + 20
                while window.busy and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
                restored = load_project(filename)
                window.restore_project(restored)
                self.assertEqual(window.operation(), 'inverted')
                self.assertEqual(window.source_selector.currentIndex(), 1)
                self.assertEqual(window.boundary_index, 0)
            window.delete_source(0)
            self.assertEqual(window.boundary_index, -1)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_legacy_auto_mask_project_migrates_to_explicit_inverted_choice(self):
        source = SourceLayer.read('mask.gbr', gerber('Soldermask,Top', [(10, 10)], polarity='Positive'))
        config = {'machine': DEFAULTS['machine'], 'mask': {**DEFAULTS['mask'], 'interpretation': 'Auto'}}
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'legacy.tracecam'
            save_project(filename, config, source.name, source.data, None, view)
            restored = load_project(filename)
            self.assertEqual(restored['config']['mask']['interpretation'], 'Mask material')

    def test_clearing_footprint_is_deferred_and_cached_for_both_operations(self):
        from tracecam.workspace import clearing_footprint
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .2},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1}}
        for operation in ('clearing', 'inverted'):
            with self.subTest(operation=operation):
                with patch('tracecam.workspace.clearing_footprint', side_effect=AssertionError('must be deferred')):
                    result = prepare_workspace(self.sources, self.anchor, 1, config, operation,
                                               boundary_index=0 if operation == 'inverted' else -1)
                    self.assertFalse(result['footprint_ready'])
                    self.assertNotIn('Burn footprint', result['layers'])
                    original_gcode = result['gcode_factory']()
                original_path = result['layers']['Exposure']
                with patch('tracecam.workspace.clearing_footprint', wraps=clearing_footprint) as calculate:
                    full = result['footprint_factory']()
                    self.assertTrue(full['footprint_ready'])
                    self.assertTrue(full['preserve_view'])
                    self.assertIn('Burn footprint', full['layers'])
                    self.assertEqual(full['layers']['Exposure'], original_path)
                    self.assertEqual(full['gcode_factory'](), original_gcode)
                    self.assertNotIn('footprint_factory', full)
                    full['artifact_factory']()
                    self.assertEqual(calculate.call_count, 1)

    def test_machining_source_is_shared_across_modes(self):
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            window.source_selector.setCurrentIndex(1)
            for mode in ('Area clearing', 'Inverted clearing', 'Calibration', 'Isolation'):
                window.mode.setCurrentText(mode)
                self.assertEqual(window.source_selector.currentIndex(), 1)
                self.assertEqual(window.selected_sources[window.operation()], 1)
            window.mode.setCurrentText('Inverted clearing')
            window.source_selector.setCurrentIndex(0)
            window.mode.setCurrentText('Area clearing')
            self.assertEqual(window.source_selector.currentIndex(), 0)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_saved_clearing_can_calculate_footprint_without_regenerating(self):
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .2},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1, 'travel_feed': 123.5}}
        result = prepare_workspace(self.sources, self.anchor, 1, config, 'clearing')
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'deferred.tracecam'
            for ready in (False, True):
                if ready:
                    result = result['footprint_factory']()
                with patch('tracecam.workspace.clearing_footprint', side_effect=AssertionError('save/load must not calculate')):
                    save_project(filename, config, self.sources[1].name, self.sources[1].data, result, view)
                    restored = load_project(filename)['result']
                self.assertEqual(restored['footprint_ready'], ready)
                self.assertEqual(restored['gcode_factory'](), result['gcode_factory']())
                self.assertEqual(restored['clearing_snapshot'].job.moves,
                                 result['clearing_snapshot'].job.moves)
                if not ready:
                    with patch('tracecam.ui.generate_mask', side_effect=AssertionError('must reuse movements')):
                        full = restored['footprint_factory']()
                    self.assertTrue(full['footprint_ready'])
                else:
                    self.assertNotIn('footprint_factory', restored)

    def test_invalid_fill_and_tiny_openings_are_rejected(self):
        artwork = aligned_layers(self.sources, self.anchor, (5, 5))[1]
        with self.assertRaisesRegex(ValueError, 'too small'):
            generate_mask(replace(artwork, geometry=box(5, 5, 5.01, 5.01)), self.machine, self.settings)
        with self.assertRaisesRegex(ValueError, 'max_power'):
            generate_mask(artwork, self.machine, replace(self.settings, power=9999))

    def test_wide_hatch_spacing_allows_export_and_reports_gaps_on_demand(self):
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .1},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': 1}}
        for operation in ('clearing', 'inverted'):
            for angle in (0, 37, 90):
                config['mask']['hatch_angle'] = angle
                result = prepare_workspace(self.sources, self.anchor, 1, config, operation,
                                           boundary_index=0 if operation == 'inverted' else -1)
                self.assertTrue(result['ready'])
                self.assertTrue(result['gcode_factory']())
                full = result['footprint_factory']()
                self.assertTrue(full['ready'])
                self.assertTrue(any('cannot be cleared' in warning for warning in full['warnings']))

    def test_board_profile_retains_internal_cutouts(self):
        outer, inner = box(1, 1, 20, 20), box(8, 8, 12, 12)
        artwork = replace(self.sources[0].artwork, geometry=Polygon(),
                          outlines=MultiLineString([outer.exterior, inner.exterior]))
        source = replace(self.sources[0], role='profile', artwork=artwork)
        profile = board_profile([source], [artwork])
        self.assertTrue(profile.equals(outer.difference(inner)))

    def test_isolation_uses_imported_profile_instead_of_default_rectangle(self):
        from tracecam.isolation import Isolation, generate_isolation
        artwork = replace(self.sources[0].artwork, geometry=box(5, 5, 7, 7))
        profile = box(4, 4, 9, 9).buffer(.5)
        settings = Isolation(**{**DEFAULTS['isolation'], 'board_x': 100, 'contour_count': 1})
        plan = generate_isolation(artwork, self.machine, settings, include_footprint=False, board=profile)
        self.assertTrue(plan.board.equals(profile))
        self.assertFalse(plan.issues)

    def test_isolation_multilayer_project_keeps_alignment_and_paths(self):
        config = {'machine': DEFAULTS['machine'], 'isolation': {**DEFAULTS['isolation'], 'contour_count': 1}}
        result = prepare_workspace(self.sources, self.anchor, 0, config, 'isolation')
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[5, 5], visible={})
        workspace = dict(sources=self.sources, anchor=self.anchor, selected={'isolation': 0, 'mask': 1},
                         settings={'isolation': config['isolation'], 'mask': DEFAULTS['mask'],
                                   'calibration': DEFAULTS['calibration']})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'isolation.tracecam'
            save_project(path, config, 'copper.gbr', self.sources[0].data, result, view, workspace)
            restored = load_project(path)
            self.assertEqual(restored['result']['gcode_factory'](), result['gcode_factory']())
            self.assertEqual(restored['result']['layer_colors'], result['layer_colors'])
            self.assertEqual(restored['result']['isolation_snapshot'].copper.translation,
                             result['isolation_snapshot'].copper.translation)

    def test_multifile_project_roundtrip_and_ui_source_selection(self):
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            window.mode.setCurrentText('Area clearing')
            window.source_selector.setCurrentIndex(1)
            window.fields['machine', 'laser_spot_x'].setText('.2')
            window.fields['machine', 'laser_spot_y'].setText('.1')
            window.fields['mask', 'hatch_spacing'].setText('.05')
            window.fields['mask', 'origin_x'].setText('7')
            self.assertEqual(window.fields['isolation', 'origin_x'].text(), '7')
            config = window.config()
            result = prepare_workspace(self.sources, self.anchor, 1, config, 'clearing')
            self.assertIn('area-clearing.gcode', result['artifacts'])
            self.assertNotIn('isolation.gcode', result['artifacts'])
            self.assertEqual(len(result['layer_colors']), 2)
            workspace = dict(sources=self.sources, anchor=self.anchor, selected=window.selected_sources,
                             settings={op: window.config(op)[op] for op in ('isolation', 'mask', 'calibration')})
            view = dict(transform=[1, 0, 0, 1, 0, 0], center=[5, 5], visible={})
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'multi.tracecam'
                save_project(path, config, 'mask.gbr', self.sources[1].data, result, view, workspace)
                restored = load_project(path)
                self.assertEqual([s.data for s in restored['workspace']['sources']], [s.data for s in self.sources])
                self.assertEqual(restored['result']['artifacts'], result['artifacts'])
                window.restore_project(restored)
                self.assertEqual(window.operation(), 'clearing')
                self.assertEqual(window.source_selector.currentIndex(), 1)
                self.assertEqual(window.config(), config)
                self.assertEqual(window.sources[0].name, 'copper.gbr')
                window.checks['Source 1: copper.gbr'].setChecked(False)
                self.assertEqual(window.result['artifacts']['area-clearing.gcode'], result['artifacts']['area-clearing.gcode'])
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_import_dialog_accepts_multiple_files(self):
        import time
        window = MainWindow()
        try:
            with tempfile.TemporaryDirectory() as folder:
                names = []
                for source in self.sources:
                    path = Path(folder) / source.name
                    path.write_bytes(source.data)
                    names.append(str(path))
                with patch('tracecam.ui.QFileDialog.getOpenFileNames', return_value=(names, '')):
                    window.open_gerber()
                deadline = time.monotonic() + 20
                while window.busy and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
                self.assertFalse(window.busy)
                self.assertEqual(len(window.sources), 2)
                self.assertEqual(window.selected_sources['clearing'], 0)
                self.assertIsNotNone(window.result)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_drag_drop_changes_visual_stack_without_changing_job(self):
        from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
        from PySide6.QtGui import QDragEnterEvent, QDropEvent
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            result = prepare_workspace(self.sources, self.anchor, 0, window.config(), 'preview')
            window.completed(window.revision, result, '')
            window.show()
            self.app.processEvents()
            stack = window.layer_stack
            copper, mask = 'Source 1: copper.gbr', 'Source 2: mask.gbr'
            self.assertGreater(window.view.layers[mask].zValue(), window.view.layers[copper].zValue())
            revision = window.revision
            selection = dict(window.selected_sources)
            before_pixel = window.view.viewport().grab().toImage().pixelColor(
                window.view.mapFromScene(6.5, -6.5))
            mime = QMimeData()
            mime.setData(stack.mime_type, copper.encode())
            enter = QDragEnterEvent(QPoint(10, 0), Qt.DropAction.MoveAction, mime,
                                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(stack, enter)
            self.assertTrue(enter.isAccepted())
            drop = QDropEvent(QPointF(10, 0), Qt.DropAction.MoveAction, mime,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(stack, drop)
            self.app.processEvents()
            self.assertTrue(drop.isAccepted())
            self.assertEqual(stack.order()[0], copper)
            self.assertGreater(window.view.layers[copper].zValue(), window.view.layers[mask].zValue())
            after_pixel = window.view.viewport().grab().toImage().pixelColor(
                window.view.mapFromScene(6.5, -6.5))
            self.assertNotEqual(before_pixel, after_pixel)
            self.assertEqual(window.revision, revision)
            self.assertEqual(window.selected_sources, selection)
            self.assertIs(window.result, result)
            window.view.display(result, {})
            self.assertGreater(window.view.layers[copper].zValue(), window.view.layers[mask].zValue())
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_ui_saves_and_restores_layer_order(self):
        import time
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            names = window.layer_stack.order()
            window.layer_stack.set_order(list(reversed(names)))
            expected = window.layer_stack.order()
            with tempfile.TemporaryDirectory() as directory:
                filename = str(Path(directory) / 'ordered.tracecam')
                with patch('tracecam.ui.QFileDialog.getSaveFileName', return_value=(filename, '')):
                    window.save_project()
                deadline = time.monotonic() + 20
                while window.busy and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
                self.assertFalse(window.busy)
                restored = load_project(filename)
                self.assertEqual(restored['view']['layer_order'], expected)
                window.layer_stack.set_order(names)
                window.restore_project(restored)
                self.assertEqual(window.layer_stack.order(), expected)
                self.assertEqual(window.view.layer_order, expected)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_delete_menu_preserves_remaining_alignment_order_and_selection(self):
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtWidgets import QMenu
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            window.selected_sources['clearing'] = 1
            window.mode.setCurrentText('Area clearing')
            result = prepare_workspace(self.sources, self.anchor, 1, window.config(), 'preview')
            window.completed(window.revision, result, '')
            window.layer_stack.set_order(['Source 2: mask.gbr', 'Exposure', 'Source 1: copper.gbr'])
            window.checks['Source 2: mask.gbr'].setChecked(False)
            before = result['layers']['Source 2: mask.gbr'].boundingRect()
            observed = []
            def choose_delete():
                menu = window.findChildren(QMenu)[-1]
                action = menu.actions()[0]
                observed.append((action.text(), action.isEnabled()))
                menu.close()
                action.trigger()
            QTimer.singleShot(0, choose_delete)
            window.show_source_menu(window.source_rows[0], QPoint(0, 0), 0)
            self.assertEqual(observed, [('Delete', True)])
            self.assertEqual([s.name for s in window.sources], ['mask.gbr'])
            self.assertEqual(window.selected_sources['clearing'], 0)
            self.assertEqual(window.source_selector.currentIndex(), 0)
            self.assertEqual(window.source_anchor, self.anchor)
            self.assertEqual(window.layer_stack.order()[0], 'Source 1: mask.gbr')
            self.assertFalse(window.checks['Source 1: mask.gbr'].isChecked())
            self.assertEqual(window.view.layers['Source 1: mask.gbr'].path().boundingRect(), before)
            self.assertIsNone(window.result)
            self.assertFalse(window.export_button.isEnabled())
            self.assertNotIn('Source 1: copper.gbr', window.view.layers)
            window.delete_source(0)
            self.assertFalse(window.sources)
            self.assertFalse(window.view.layers)
            self.assertIsNone(window.source_anchor)
            self.assertEqual(window.source.text(), '')
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
