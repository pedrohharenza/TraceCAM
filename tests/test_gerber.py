import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from shapely.geometry import GeometryCollection, LineString, Point, box

from tracecam.cli import export_copper, main
from tracecam.gerber import _compose_shapes, load_copper, preview_svg

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures'
REFERENCE = ROOT / 'examples' / 'gerber' / 'PCB_Project-Top Layer.gbr'


class GerberTests(unittest.TestCase):
    def test_batched_composition_matches_ordered_operations(self):
        # Cross the chunk boundary, erase overlapping regions, then redraw.
        objects = [(box(i * .01, 0, i * .01 + 1, 2), True) for i in range(1030)]
        objects += [
            (LineString([(-1, 1), (14, 1)]), True),
            (box(2, -1, 5, 3), False),
            (box(4, -1, 7, 3), False),
            (LineString([(9, 1), (10, 1)]), False),
            (box(3, .5, 4, 1.5), True),
            (LineString([(3, 1), (6, 1)]), True),
            (box(3.25, .75, 3.75, 1.25), False),
        ]
        copper, outlines = GeometryCollection(), GeometryCollection()
        for shape, dark in objects:
            if shape.area == 0:
                outlines = outlines.union(shape) if dark else outlines.difference(shape)
            elif dark:
                copper = copper.union(shape)
            else:
                copper = copper.difference(shape)
                outlines = outlines.difference(shape)
        actual_copper, actual_outlines = _compose_shapes(iter(objects))
        self.assertTrue(actual_copper.equals(copper))
        self.assertTrue(actual_outlines.equals(outlines))

    def load_text(self, text, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'test.gbr'
            source.write_text(text, encoding='utf-8')
            return load_copper(source, **kwargs)

    def test_pads_and_track_union(self):
        copper = load_copper(FIXTURES / 'copper-simple.gbr')
        self.assertEqual(copper.source_bounds, (-1, -1, 5, 1))
        self.assertAlmostEqual(copper.geometry.area, 10)
        self.assertTrue(copper.geometry.contains(Point(2, 0)))
        self.assertFalse(copper.geometry.contains(Point(2, 0.6)))

    def test_clear_then_dark_region(self):
        copper = load_copper(FIXTURES / 'copper-cutout.gbr')
        self.assertAlmostEqual(copper.geometry.area, 88)
        self.assertTrue(copper.geometry.contains(Point(0, 0)))
        self.assertFalse(copper.geometry.contains(Point(1.5, 0)))
        self.assertTrue(copper.geometry.contains(Point(3, 0)))

    def test_retraced_region_cut_in_preserves_hole(self):
        text = '''%TF.FileFunction,Copper,L1,Top*%
%FSLAX46Y46*%
%MOMM*%
%LPD*%
G01*
G36*
X0Y0D02*
X10000000Y0D01*
X10000000Y10000000D01*
X0Y10000000D01*
X0Y0D01*
X2000000Y2000000D01*
X2000000Y4000000D01*
X4000000Y4000000D01*
X4000000Y2000000D01*
X2000000Y2000000D01*
X0Y0D01*
G37*
M02*
'''
        copper = self.load_text(text)
        self.assertAlmostEqual(copper.geometry.area, 96)
        self.assertFalse(copper.geometry.contains(Point(3, 3)))
        self.assertTrue(copper.geometry.contains(Point(7, 7)))

    def test_circle_flash_and_deterministic_output(self):
        import math
        text = (FIXTURES / 'copper-simple.gbr').read_text()
        text = text[:text.index('D10*')] + 'D11*\nX0Y0D03*\nM02*\n'
        copper = self.load_text(text)
        self.assertAlmostEqual(copper.geometry.area, math.pi / 4, delta=0.0032)
        self.assertEqual(copper.geometry.bounds, (-0.5, -0.5, 0.5, 0.5))
        self.assertEqual(preview_svg(copper, 'circle'), preview_svg(self.load_text(text), 'circle'))

    def test_inch_units(self):
        text = (FIXTURES / 'copper-simple.gbr').read_text().replace('MOMM', 'MOIN')
        copper = self.load_text(text)
        for actual, expected in zip(copper.source_bounds, (-25.4, -25.4, 127, 25.4)):
            self.assertAlmostEqual(actual, expected)
        self.assertAlmostEqual(copper.geometry.area, 10 * 25.4**2)

    def test_placement_preserves_shape_and_validates_work_area(self):
        path = FIXTURES / 'copper-simple.gbr'
        copper = load_copper(path, origin=(3, 4), work_area=(10, 10))
        self.assertEqual(copper.geometry.bounds, (3, 4, 9, 6))
        self.assertEqual(copper.translation, (4, 5))
        self.assertAlmostEqual(copper.geometry.area, 10)
        for kwargs in ({'work_area': (10, 10)}, {'origin': (9, 9), 'work_area': (10, 10)},
                       {'origin': (float('nan'), 0)}, {'work_area': (-1, 10)}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                load_copper(path, **kwargs)

    def test_rejects_unsupported_and_truncated_artwork(self):
        base = (FIXTURES / 'copper-simple.gbr').read_text()
        variants = [base.replace('M02*', ''), base.replace('G01*', 'G99*'),
                    base.replace('G01*', '%SRX2Y2I1J1*%'),
                    base.replace('G01*', 'G01*\nG36*\nX0Y0D02*\nX1000000Y0D01*\nX0Y0D01*\nG37*'),
                    base.replace('D11*', 'D99*'), base.replace('M02*', 'G36*\nM02*')]
        for text in variants:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.load_text(text)

    def artwork(self, commands):
        return self.load_text('%FSLAX46Y46*%\n%MOMM*%\n' + commands + '\nM02*\n')

    def test_layer_metadata_is_optional_and_does_not_restrict_import(self):
        base = (FIXTURES / 'copper-simple.gbr').read_text()
        for function in ('Copper,L2,Bot', 'Soldermask,Top', 'Legend,Bot', 'Profile,NP'):
            artwork = self.load_text(base.replace('Copper,L1,Top', function).replace('Positive', 'Negative'))
            self.assertAlmostEqual(artwork.geometry.area, 10)
            self.assertEqual(artwork.file_function, tuple(function.split(',')))
            self.assertEqual(artwork.file_polarity, 'Negative')
        no_metadata = '\n'.join(line for line in base.splitlines() if not line.startswith('%TF'))
        artwork = self.load_text(no_metadata)
        self.assertAlmostEqual(artwork.geometry.area, 10)
        self.assertFalse(artwork.file_function)

    def test_obround_polygon_and_aperture_holes(self):
        import math
        for aperture, area in (('O,4X2', 4+math.pi), ('P,4X4X45', 8), ('C,4X2', 3*math.pi)):
            with self.subTest(aperture=aperture):
                artwork = self.artwork(f'%ADD10{aperture}*%\nD10*\nX0Y0D03*')
                self.assertAlmostEqual(artwork.geometry.area, area, delta=.03)
        holed = self.artwork('%ADD10C,4X2*%\nD10*\nX0Y0D03*')
        self.assertFalse(holed.geometry.contains(Point(0, 0)))

    def test_macro_holes_are_transparent_not_layer_clear_operations(self):
        body = '%AMring*1,1,4,0,0*1,0,2,0,0*%\n%ADD10ring*%\nD10*\nX0Y0D03*'
        ring = self.artwork(body)
        self.assertFalse(ring.geometry.contains(Point(0, 0)))
        overlaid = self.artwork('%ADD11C,1*%\nD11*\nX0Y0D03*\n' + body)
        self.assertTrue(overlaid.geometry.contains(Point(0, 0)))
        cleared = self.artwork('%ADD11R,6X6*%\nD11*\nX0Y0D03*\n%LPC*%\n' + body)
        self.assertTrue(cleared.geometry.contains(Point(0, 0)))
        self.assertFalse(cleared.geometry.contains(Point(1.5, 0)))

    def test_arcs_and_curved_regions(self):
        import math
        arc = self.artwork('%ADD10C,1*%\nD10*\nG75*\nX2000000Y0D02*\nG03X-2000000Y0I-2000000J0D01*')
        self.assertTrue(arc.geometry.contains(Point(0, 2)))
        self.assertFalse(arc.geometry.contains(Point(0, -2)))
        self.assertAlmostEqual(arc.geometry.area, 2*math.pi+math.pi/4, delta=.03)
        abbreviated = self.artwork('%ADD10C,1*%\nD10*\nG75*\nX2000000Y0D02*\nG3X-2000000Y0I-2000000J0D01*')
        self.assertTrue(arc.geometry.equals(abbreviated.geometry))
        full = self.artwork('%ADD10C,1*%\nD10*\nG75*\nX2000000Y0D02*\nG02X2000000Y0I-2000000J0D01*')
        self.assertFalse(full.geometry.contains(Point(0, 0)))
        self.assertAlmostEqual(full.geometry.area, 4*math.pi, delta=.03)
        region = self.artwork('G75*\nG36*\nX2000000Y0D02*\nG03X-2000000Y0I-2000000J0D01*\nG01X2000000Y0D01*\nG37*')
        self.assertAlmostEqual(region.geometry.area, 2*math.pi, delta=.02)
        self.assertTrue(region.geometry.contains(Point(0, 1)))

    def test_aperture_transforms_do_not_move_flash_positions(self):
        artwork = self.artwork('%ADD10R,4X2*%\n%LR90*%\n%LS2*%\nD10*\nX10000000Y10000000D03*')
        for actual, expected in zip(artwork.geometry.bounds, (8, 6, 12, 14)):
            self.assertAlmostEqual(actual, expected)
        mirrored = self.artwork('%AMoffset*1,1,2,2,0*%\n%ADD10offset*%\n%LMX*%\nD10*\nX10000000Y10000000D03*')
        self.assertAlmostEqual(mirrored.geometry.centroid.x, 8)

    def test_step_repeat_includes_regions_and_preserves_clear_order(self):
        artwork = self.artwork('%ADD10R,2X2*%\n%ADD11C,1*%\n%SRX2Y2I5J6*%\nD10*\nX0Y0D03*\n%LPC*%\nD11*\nX0Y0D03*\n%LPD*%\nG36*\nX10000000Y0D02*\nX11000000Y0D01*\nX11000000Y1000000D01*\nX10000000Y1000000D01*\nG37*\n%SR*%')
        self.assertEqual(artwork.object_count, 12)
        for x, y in ((0, 0), (5, 0), (0, 6), (5, 6)):
            self.assertFalse(artwork.geometry.contains(Point(x, y)))
            self.assertTrue(artwork.geometry.contains(Point(x+.8, y)))
            self.assertTrue(artwork.geometry.contains(Point(x+10.5, y+.5)))

    def test_rectangular_aperture_stroke(self):
        artwork = self.artwork('%ADD10R,2X1*%\nD10*\nX0Y0D02*\nX4000000Y0D01*')
        self.assertAlmostEqual(artwork.geometry.area, 6)
        self.assertEqual(artwork.geometry.bounds, (-1, -.5, 5, .5))

    def test_incremental_trailing_zero_and_legacy_transforms(self):
        commands = '%ADD10C,0.2*%\nD10*\nX010000Y010000D03*\nX010000Y010000D03*\nM02*'
        artwork = self.load_text('%FSTIX24Y24*%\n%MOMM*%\n'+commands)
        self.assertTrue(artwork.geometry.contains(Point(1, 1)))
        self.assertTrue(artwork.geometry.contains(Point(2, 2)))
        transformed = self.artwork('%SFA2B3*%\n%OFA5B6*%\n%ADD10R,2X2*%\nD10*\nX0Y0D03*')
        self.assertEqual(transformed.geometry.bounds, (3, 3, 7, 9))

    def test_rotated_macro_rectangle(self):
        artwork = self.artwork('%AMdiagonal*21,1,4,0.5,0,0,45*%\n%ADD10diagonal*%\nD10*\nX0Y0D03*')
        self.assertTrue(artwork.geometry.contains(Point(1, 1)))
        self.assertFalse(artwork.geometry.contains(Point(1, -1)))
        self.assertAlmostEqual(artwork.geometry.area, 2)

    def test_aperture_blocks(self):
        artwork = self.artwork('%ADD10R,1X1*%\n%ABD20*%\nD10*\nX0Y0D03*\nX2000000Y0D03*\n%AB*%\nD20*\nX10000000Y10000000D03*')
        self.assertEqual(artwork.object_count, 1)
        self.assertAlmostEqual(artwork.geometry.area, 2)
        self.assertTrue(artwork.geometry.contains(Point(10, 10)))
        self.assertTrue(artwork.geometry.contains(Point(12, 10)))

    def test_zero_width_outlines_can_be_previewed(self):
        artwork = self.artwork('%ADD10C,0*%\nD10*\nX0Y0D02*\nX10000000Y0D01*\nX10000000Y10000000D01*')
        self.assertTrue(artwork.geometry.is_empty)
        self.assertEqual(artwork.preview_geometry.bounds, (0, 0, 10, 10))
        self.assertAlmostEqual(artwork.outlines.length, 20)
        self.assertTrue(artwork.warnings)
        self.assertIn('stroke-width', preview_svg(artwork, 'outline'))

    def test_legacy_negative_image_has_explicit_preview_extent(self):
        artwork = self.artwork('%IPNEG*%\n%ADD10C,2*%\nD10*\nX0Y0D03*')
        self.assertFalse(artwork.geometry.contains(Point(0, 0)))
        self.assertTrue(artwork.geometry.contains(Point(.9, .9)))
        self.assertTrue(any('bounding rectangle' in message for message in artwork.warnings))

    def test_reference_board_and_svg(self):
        copper = load_copper(REFERENCE)
        self.assertEqual(copper.object_count, 244)
        self.assertTrue(copper.geometry.is_valid)
        self.assertGreater(copper.geometry.area, 497)
        self.assertLess(copper.geometry.area, 24 * 34)
        self.assertAlmostEqual(copper.source_bounds[2] - copper.source_bounds[0], 23.999)
        self.assertAlmostEqual(copper.source_bounds[3] - copper.source_bounds[1], 33.999)
        # Known pad centers, from the source, must survive region composition.
        self.assertTrue(copper.geometry.contains(Point(144.93452, -117.4656)))
        root = ET.fromstring(preview_svg(copper, 'board & <test>'))
        ns = {'s': 'http://www.w3.org/2000/svg'}
        group = root.find('s:g', ns)
        self.assertEqual(group.attrib['fill-rule'], 'evenodd')
        self.assertIn('scale(1 -1)', group.attrib['transform'])
        self.assertTrue(group.findall('s:path', ns))

    def test_export_and_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'preview'
            self.assertEqual(main(['preview-gerber', '--input', str(REFERENCE),
                                   '--output', str(output), '--origin', '5', '5',
                                   '--work-area', '100', '100']), 0)
            self.assertEqual({p.name for p in output.iterdir()}, {'copper.svg', 'import.json'})
            report = json.loads((output / 'import.json').read_text())
            self.assertEqual(report['placed_bounds'][:2], [5, 5])
            with self.assertRaises(ValueError):
                export_copper(REFERENCE, output)


if __name__ == '__main__':
    unittest.main()
