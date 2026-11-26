import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from shapely.geometry import Point

from tracecam.cli import export_copper, main
from tracecam.gerber import load_copper, preview_svg

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures'
REFERENCE = ROOT / 'examples' / 'gerber' / 'PCB_Project-Top Layer.gbr'


class GerberTests(unittest.TestCase):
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
        variants = [base.replace('Copper,L1,Top', 'Copper,L2,Bot'),
                    base.replace('Positive', 'Negative'), base.replace('M02*', ''),
                    base.replace('G01*', 'G02*'), base.replace('G01*', 'G99*'),
                    base.replace('G01*', '%SRX2Y2I1J1*%'),
                    base.replace('G01*', '%LMX*%'),
                    base.replace('G01*', '%AMcustom*1,1,1,0,0*%'),
                    base.replace('ADD11C,1', 'ADD11C,1X0.2'),
                    base.replace('G01*', 'G01*\nG36*\nX0Y0D02*\nX1000000Y0D01*\nX0Y0D01*\nG37*'),
                    base.replace('D11*', 'D99*'), base.replace('M02*', 'G36*\nM02*')]
        for text in variants:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.load_text(text)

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
