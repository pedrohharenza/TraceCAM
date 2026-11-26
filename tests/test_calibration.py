import json
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from tracecam.cli import export_job, load_config
from tracecam.core import Calibration, Expose, Machine, generate
from tracecam.export import gcode, svg


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "calibration.json"


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.machine = Machine("grbl-1.1", 100, 100, 1000, "M4", 100, 100, 0.2, 0.1)
        self.settings = dict(speeds=[300, 600], powers=[100, 200], origin_x=10,
                             origin_y=10, square_size=5, gap=3, hatch_spacing=2, passes=2)

    def job(self):
        return generate(self.machine, Calibration(**self.settings))

    def test_grid_geometry_and_repeated_passes(self):
        job = self.job()
        self.assertEqual([(s.x, s.y) for s in job.samples], [(10, 10), (21, 10), (10, 21), (21, 21)])
        # Four hatch lines plus horizontal and vertical isolated lines, repeated twice.
        self.assertEqual(len(job.moves), 96)
        self.assertEqual(job.moves[:12], job.moves[12:24])
        self.assertEqual([(m.x, m.y) for m in job.moves[8:10]], [(10, 18), (15, 18)])
        self.assertEqual([(m.x, m.y) for m in job.moves[10:12]], [(18, 10), (18, 15)])
        self.assertAlmostEqual(job.moves[6].y, 15)
        self.assertEqual(job, self.job())

    def test_gcode_state_at_every_motion(self):
        job = self.job()
        for mode in ("M3", "M4"):
            machine = replace(self.machine, laser_mode=mode)
            text = gcode(generate(machine, Calibration(**self.settings)))
            enabled, power, motion_index = False, 0, 0
            for line in text.splitlines():
                if line.startswith(";"):
                    continue
                words = line.split()
                if "M5" in words:
                    enabled = False
                if mode in words:
                    enabled = True
                for word in words:
                    if word.startswith("S"):
                        power = float(word[1:])
                if words[0] in ("G0", "G1"):
                    move = job.moves[motion_index]
                    motion_index += 1
                    if isinstance(move, Expose):
                        self.assertTrue(enabled)
                        self.assertEqual(power, move.power)
                        self.assertIn(f"F{int(move.feed)}", words)
                    else:
                        self.assertFalse(enabled)
                        self.assertEqual(power, 0)
            self.assertEqual(motion_index, len(job.moves))
            self.assertFalse(enabled)
            self.assertEqual(power, 0)
            for command in ("G21", "G90", "G94", "G54", "G92.1"):
                self.assertIn(command, text.splitlines())

    def test_svg_matches_quantized_movement_endpoints(self):
        job = self.job()
        root = ET.fromstring(svg(job))
        segments = root.findall(".//{http://www.w3.org/2000/svg}line")
        self.assertEqual(len(segments), len(job.moves) - 1)
        for segment, start, end in zip(segments, job.moves, job.moves[1:]):
            self.assertEqual(float(segment.attrib["x1"]), round(start.x, 4))
            self.assertEqual(float(segment.attrib["y1"]), round(start.y, 4))
            self.assertEqual(float(segment.attrib["x2"]), round(end.x, 4))
            self.assertEqual(float(segment.attrib["y2"]), round(end.y, 4))

    def test_invalid_parameters(self):
        cases = [dict(speeds=[]), dict(powers=[1001]), dict(speeds=[float("nan")]),
                 dict(powers=[float("inf")]), dict(passes=True), dict(passes=0),
                 dict(origin_x=-1), dict(origin_y=99), dict(hatch_spacing=0),
                 dict(hatch_spacing=6), dict(passes=1.5), dict(speeds=[0.000001])]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                generate(self.machine, Calibration(**(self.settings | changes)))
        with self.assertRaises(ValueError):
            replace(self.machine, controller="unknown")

    def test_large_calibration_has_no_movement_or_hatch_count_cap(self):
        machine = replace(self.machine, width=200, height=200, max_travel_x=200, max_travel_y=200)
        for size, passes, expected in ((5, 11, 110066), (101, 1, 202006)):
            with self.subTest(size=size, passes=passes):
                settings = Calibration(**(self.settings | dict(speeds=[300], powers=[100],
                                       square_size=size, hatch_spacing=.001, passes=passes)))
                job = generate(machine, settings)
                self.assertEqual(len(job.moves), expected)
                self.assertGreater(len(job.moves), 100_000)
                self.assertEqual(sum(line.startswith(('G0 ', 'G1 ')) for line in gcode(job).splitlines()), expected)

    def test_machine_travel_and_spot_validation(self):
        for changes in (dict(max_travel_x=99), dict(max_travel_y=99),
                        dict(max_travel_x=float("nan")), dict(laser_spot_x=0),
                        dict(laser_spot_y=-1), dict(laser_spot_y=float("inf"))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.machine, **changes)

    def test_burn_footprint_margins_on_both_axes(self):
        for axis in ("x", "y"):
            # Centerlines fit; the configured burn ellipse does not.
            with self.subTest(axis=axis), self.assertRaisesRegex(ValueError, "footprint"):
                generate(self.machine, Calibration(**(self.settings | {f"origin_{axis}": 0.01})))
        settings = Calibration(**(self.settings | dict(speeds=[300], powers=[100])))
        for axis in ("x", "y"):
            # Right/top centerline is 18 mm; leave less than a radius.
            with self.subTest(axis=axis), self.assertRaisesRegex(ValueError, "footprint"):
                generate(replace(self.machine, **{"width" if axis == "x" else "height": 18.01}), settings)
        generate(replace(self.machine, width=18.1, height=18.05), settings)

    def test_preview_sweeps_elliptical_spot_on_each_exposure(self):
        root = ET.fromstring(svg(self.job()))
        ns = {"svg": "http://www.w3.org/2000/svg"}
        paths = root.findall(".//svg:g[@id='burn-footprints']/svg:path", ns)
        self.assertEqual(len(paths), 48)
        for path in paths:
            self.assertEqual(path.attrib["transform"], "scale(0.1 0.05)")
        # Horizontal and vertical test lines are both included in the footprint layer.
        self.assertEqual(paths[4].attrib["d"], "M 100.0 360.0 L 150.0 360.0")
        self.assertEqual(paths[5].attrib["d"], "M 180.0 200.0 L 180.0 300.0")

    def test_export_and_reproduction(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "job"
            export_job(EXAMPLE, output)
            self.assertEqual({p.name for p in output.iterdir()}, {"calibration.gcode", "calibration.svg", "settings.json"})
            copy = Path(directory) / "copy"
            export_job(output / "settings.json", copy)
            for file in output.iterdir():
                self.assertEqual(file.read_bytes(), (copy / file.name).read_bytes())
            with self.assertRaises(ValueError):
                export_job(EXAMPLE, output)

    def test_failed_write_does_not_publish_partial_job(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "job"
            with patch.object(Path, "write_text", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    export_job(EXAMPLE, output)
            self.assertFalse(output.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_unknown_config_fields_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            config = json.loads(EXAMPLE.read_text())
            config["machine"]["typo"] = 1
            path = Path(directory) / "bad.json"
            path.write_text(json.dumps(config))
            with self.assertRaises(ValueError):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
