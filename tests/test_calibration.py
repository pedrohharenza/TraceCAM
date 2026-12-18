import json
import math
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from tracecam.cli import export_job, load_config
from tracecam.core import Calibration, Expose, Machine, MotionJob, Travel, generate
from tracecam.export import gcode, svg


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "calibration.json"


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.machine = Machine("grbl-1.1", 100, 100, 1000, "M4", 100, 100, 0.2, 0.1)
        self.settings = dict(speeds=[300, 600], powers=[100, 200], origin_x=10,
                             origin_y=10, square_size=5, gap=3, hatch_spacing=2, passes=2)

    def job(self):
        return generate(self.machine, Calibration(**self.settings))

    def test_modal_m4_preserves_process_changes_across_zero_power_travel(self):
        moves = (Travel(1, 1), Expose(2, 1, 300, 100), Expose(2, 2, 600, 200),
                 Travel(1, 1, 900), Expose(1, 2, 300, 100))
        job = MotionJob(self.machine, moves, 1)
        lines = gcode(job).splitlines()
        self.assertEqual([line for line in lines if not line.startswith(';')], [
            'M4 S0', 'G21', 'G90', 'G94', 'G17', 'G54', 'G92.1',
            'G0 X1 Y1 S0', 'G1 X2 Y1 F300 S100',
            'G1 X2 Y2 F600 S200', 'G1 X1 Y1 F900 S0',
            'G1 X1 Y2 F300 S100', 'M5', 'S0'])
        m3 = replace(job, machine=replace(self.machine, laser_mode='M3'))
        self.assertEqual(gcode(m3).splitlines().count('M3 S0'), 3)

    def test_mainsail_header_uses_exported_paths_and_all_travel(self):
        machine = replace(self.machine, material="FR-4", max_power=800)
        moves = (Travel(3, 4), Expose(6, 8, 300, 400), Travel(6, 10, 120),
                 Expose(3, 6, 600, 200), Travel(9, 14))
        text = gcode(MotionJob(machine, moves, 2))
        # Travel and exposure times: 0.2 + 1 + 1 + 0.5 + 1 seconds.
        header = text.splitlines()[:9]
        self.assertEqual(header, [
            "; MACHINE_MODE: LASER", "; GENERATOR: TraceCAM", "; MATERIAL: FR-4",
            "; WIDTH: 3", "; HEIGHT: 6", "; ESTIMATED_TIME: 3.7",
            "; PASSES: 2", "; MAX_POWER: 50", "; SPEED: 600",
        ])
        self.assertLess(len("\r\n".join(header).encode()), 1024)
        self.assertIn("G1 X6 Y8 F300 S400", text)

    def test_mainsail_calibration_header(self):
        text = gcode(self.job())
        self.assertTrue(text.startswith("; MACHINE_MODE: LASER\n; GENERATOR: TraceCAM\n"))
        self.assertNotIn("; MATERIAL:", text)
        self.assertIn("; PASSES: 2\n; MAX_POWER: 20\n; SPEED: 600\n", text)

    def test_material_cannot_inject_commands(self):
        for label in ("PCB\nG1 X1", "stop!", "a" * 65, None):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "material"):
                replace(self.machine, material=label)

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

    def test_independent_test_line_switches_and_passes(self):
        baseline = self.job()
        for horizontal in (False, True):
            for vertical in (False, True):
                with self.subTest(horizontal=horizontal, vertical=vertical):
                    settings = Calibration(**(self.settings | dict(
                        horizontal_test_lines=horizontal, vertical_test_lines=vertical)))
                    job = generate(self.machine, settings)
                    expected = []
                    for offset in range(0, len(baseline.moves), 12):
                        expected.extend(baseline.moves[offset:offset+8])
                        if horizontal:
                            expected.extend(baseline.moves[offset+8:offset+10])
                        if vertical:
                            expected.extend(baseline.moves[offset+10:offset+12])
                    self.assertEqual(job.moves, tuple(expected))
                    self.assertEqual(job.samples, baseline.samples)

    def test_disabled_test_lines_do_not_require_extra_board_space(self):
        settings = Calibration(**(self.settings | dict(
            speeds=[300], powers=[100], horizontal_test_lines=False, vertical_test_lines=False)))
        machine = replace(self.machine, width=15.2, height=15.2)
        generate(machine, settings)
        for field in ('horizontal_test_lines', 'vertical_test_lines'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                generate(machine, replace(settings, **{field: True}))

    def test_burned_labels_are_real_strokes_with_sample_settings(self):
        from tracecam.core import Travel
        from tracecam.lettering import label_text, strokes, LINE_PITCH
        settings = Calibration(**(self.settings | dict(burn_labels=True)))
        job = generate(self.machine, settings)
        # Each sample has 24 original moves (two passes), then a label once.
        offset = 0
        for sample in job.samples:
            expected = []
            for line, text in enumerate(label_text(sample.power, sample.feed)):
                for start, end in strokes(text, sample.x, sample.y+11+(1-line)*LINE_PITCH):
                    expected.extend((Travel(*start), Expose(*end, sample.feed, sample.power)))
            self.assertEqual(job.moves[offset+24:offset+24+len(expected)], tuple(expected))
            offset += 24 + len(expected)
        self.assertEqual(offset, len(job.moves))
        self.assertGreater(job.samples[2].y, self.job().samples[2].y)
        text = gcode(job)
        self.assertEqual(sum(line.startswith(('G0 ', 'G1 ')) for line in text.splitlines()), len(job.moves))
        self.assertEqual(len(ET.fromstring(svg(job)).findall('.//{http://www.w3.org/2000/svg}line')), len(job.moves)-1)

    def test_label_font_size_scales_strokes_and_layout(self):
        settings = Calibration(**self.settings, font_size=3)
        self.assertEqual(generate(self.machine, settings).moves, self.job().moves)
        labeled = replace(settings, burn_labels=True)
        job = generate(self.machine, labeled)
        # Two lines of 3 mm letters, with baselines 4.5 mm apart.
        self.assertAlmostEqual(job.moves[24].y, 10 + 11 + 4.5 + 3)
        self.assertAlmostEqual(job.moves[25].x - job.moves[24].x, 1.8)
        self.assertAlmostEqual(job.samples[1].x, 10 + 3.3 * 3 + 3)
        self.assertAlmostEqual(job.samples[2].y, 10 + 11 + 4.5 + 3 + 3)
        with self.assertRaisesRegex(ValueError, 'pattern exceeds work area'):
            generate(replace(self.machine, width=32), labeled)
        with self.assertRaisesRegex(ValueError, 'font_size'):
            replace(settings, font_size=0)

    def test_label_gap_from_square_and_test_line_clearance(self):
        settings = Calibration(**(self.settings | dict(
            speeds=[300], powers=[100], square_size=1, hatch_spacing=.1,
            passes=1, vertical_test_lines=False, font_size=.4, label_gap_y=.2)))
        for gap, line_y in ((3, 14), (.5, 12.7)):
            plain = replace(settings, gap=gap)
            offset = len(generate(self.machine, plain).moves)
            job = generate(self.machine, replace(plain, burn_labels=True))
            self.assertAlmostEqual(min(m.y for m in job.moves[offset:]), 11.2)
            self.assertAlmostEqual(job.moves[offset-1].y, line_y)
        with self.assertRaisesRegex(ValueError, 'label_gap_y'):
            replace(settings, label_gap_y=-.1)

    def test_label_decimal_values_and_bounds(self):
        from tracecam.lettering import label_text
        self.assertEqual(label_text(123.45, 678.9), ('S123.45', 'F678.9'))
        settings = Calibration(**(self.settings | dict(
            speeds=[678.9], powers=[123.45], passes=1,
            horizontal_test_lines=False, vertical_test_lines=False)))
        machine = replace(self.machine, width=18, height=18)
        generate(machine, settings)
        with self.assertRaisesRegex(ValueError, 'pattern exceeds work area'):
            generate(machine, replace(settings, burn_labels=True))
        generate(self.machine, replace(settings, burn_labels=True))

    def test_axis_settings_apply_to_hatches_test_lines_and_labels(self):
        from tracecam.lettering import label_text
        settings = Calibration(**(self.settings | dict(
            speeds_x=[300, 500], speeds_y=[600, 800],
            powers_x=[100, 200], powers_y=[300, 400],
            passes=1, hatch_angle=45, burn_labels=True)))
        job = generate(self.machine, settings)
        self.assertEqual(len(job.samples), 4)
        self.assertEqual(label_text(100, 300, 300, 600), ('SX100', 'SY300', 'FX300', 'FY600'))
        # Hatch, isolated test lines, and letters all use the same segment rule.
        for start, end in zip(job.moves, job.moves[1:]):
            if not isinstance(end, Expose):
                continue
            sample = max((s for s in job.samples if s.x <= start.x and s.y <= start.y),
                         key=lambda s: (s.y, s.x))
            angle = math.atan2(abs(end.y-start.y), abs(end.x-start.x))/(math.pi/2)
            self.assertAlmostEqual(end.feed, sample.feed_x*(1-angle)+sample.feed_y*angle)
            self.assertAlmostEqual(end.power, sample.power_x*(1-angle)+sample.power_y*angle)
        self.assertIn('X: F300 mm/min, S100; Y: F600 mm/min, S300', svg(job))
        self.assertIn('F450 S200', gcode(job))

    def test_axis_settings_validate_pairs_and_unused_power(self):
        for changes in (dict(speeds_x=[300]), dict(powers_y=[200]),
                        dict(speeds_x=[]), dict(powers_x=[100, 0]),
                        dict(speeds_y=[600, float('nan')]),
                        dict(powers_y=[100, 1001], vertical_test_lines=False),
                        dict(speeds_x=[.000001, 600])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                generate(self.machine, Calibration(**(self.settings | changes)))

    def test_legacy_calibration_matches_explicit_equal_axes(self):
        original = self.job()
        explicit = generate(self.machine, Calibration(**(self.settings | dict(
            speeds_x=self.settings['speeds'], speeds_y=self.settings['speeds'],
            powers_x=self.settings['powers'], powers_y=self.settings['powers']))))
        self.assertEqual(original.moves, explicit.moves)
        self.assertEqual(gcode(original), gcode(explicit))

    def test_hatch_angles_and_directions(self):
        for angle in (0, 45, 90, 135, 180, 270, -30, 390):
            for alternating in (False, True):
                with self.subTest(angle=angle, alternating=alternating):
                    settings = Calibration(**(self.settings | dict(
                        speeds=[300], powers=[100], passes=1,
                        hatch_angle=angle, alternate_hatch=alternating)))
                    job = generate(self.machine, settings)
                    hatch = job.moves[:-4]  # Separate axis test lines remain unchanged.
                    self.assertGreaterEqual(len(hatch), 4)
                    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
                    for index, (start, end) in enumerate(zip(hatch[::2], hatch[1::2])):
                        dx, dy = end.x-start.x, end.y-start.y
                        self.assertAlmostEqual(dx*uy-dy*ux, 0)
                        sign = -1 if alternating and index % 2 else 1
                        self.assertGreater(sign*(dx*ux+dy*uy), 0)
                        for point in (start, end):
                            self.assertTrue(10 <= point.x <= 15)
                            self.assertTrue(10 <= point.y <= 15)
                    self.assertEqual([(m.x, m.y) for m in job.moves[-4:]],
                                     [(10, 18), (15, 18), (18, 10), (18, 15)])

    def test_hatch_overlap_uses_angle_and_elliptical_spot(self):
        settings = Calibration(**(self.settings | dict(
            speeds=[300], powers=[100], passes=1, overlap_percent=0)))
        horizontal = generate(self.machine, settings)
        vertical = generate(self.machine, replace(settings, hatch_angle=90))
        self.assertEqual((len(horizontal.moves)-4)//2, 51)
        self.assertEqual((len(vertical.moves)-4)//2, 26)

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
                        self.assertEqual(enabled, mode == "M4")
                        self.assertIn("S0", words)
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
                 dict(hatch_spacing=6), dict(passes=1.5), dict(speeds=[0.000001]),
                 dict(hatch_angle=float('nan')), dict(hatch_angle=float('inf')),
                 dict(hatch_angle=True), dict(alternate_hatch=1), dict(alternate_hatch='false'),
                 dict(horizontal_test_lines=1), dict(vertical_test_lines='false'), dict(burn_labels=1)]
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
