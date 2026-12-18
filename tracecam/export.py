"""Render the same validated movements as GRBL G-code and SVG."""

from math import hypot
import re

from .cancellation import checkpoint

from .core import Expose, Job, Machine, MotionJob, Travel, validate_moves


def fmt(value):
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def _laser_header(job: Job | MotionJob) -> list[str]:
    # Estimate in work coordinates. The actual initial position is unknown.
    # The Klipper laser parser starts at F1500 and G0 retains the last feed.
    x = y = seconds = peak_power = peak_feed = 0.0
    feed = 1500.0
    left = bottom = float('inf')
    right = top = 0.0
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        nx, ny = round(move.x, 4), round(move.y, 4)
        if move.feed is not None:
            feed = round(move.feed, 4)
        seconds += hypot(nx - x, ny - y) * 60 / feed
        if isinstance(move, Expose):
            # Include the start of each stroke, even when reached by G0.
            left, right = min(left, x, nx), max(right, x, nx)
            bottom, top = min(bottom, y, ny), max(top, y, ny)
            peak_power = max(peak_power, round(move.power, 4))
            peak_feed = max(peak_feed, feed)
        x, y = nx, ny

    lines = ["; MACHINE_MODE: LASER", "; GENERATOR: TraceCAM"]
    if job.machine.material.strip():
        lines.append(f"; MATERIAL: {job.machine.material.strip()}")
    if peak_feed:
        lines.extend((f"; WIDTH: {fmt(right - left)}", f"; HEIGHT: {fmt(top - bottom)}"))
    if seconds:
        lines.append(f"; ESTIMATED_TIME: {fmt(max(0.0001, seconds))}")
    lines.append(f"; PASSES: {job.passes}")
    if peak_feed:
        lines.extend((f"; MAX_POWER: {fmt(peak_power / job.machine.max_power * 100)}",
                      f"; SPEED: {fmt(peak_feed)}"))
    return lines


def upgrade_calibration_header(text: str, machine: Machine, passes: int) -> str:
    """Add metadata to a saved TraceCAM calibration without replanning its paths."""
    if not text.startswith("; TraceCAM calibration - "):
        return text

    # Old projects store the emitted program, not the original movement list.
    # Only read TraceCAM's two calibration motion formats.
    moves = []
    for index, line in enumerate(text.splitlines()):
        if index % 512 == 0:
            checkpoint()
        if line.startswith("G0 "):
            match = re.fullmatch(r"G0 X([0-9.]+) Y([0-9.]+) S0", line)
            if not match:
                return text
            moves.append(Travel(*map(float, match.groups())))
        elif line.startswith("G1 "):
            match = re.fullmatch(r"G1 X([0-9.]+) Y([0-9.]+) F([0-9.]+) S([0-9.]+)", line)
            if not match:
                return text
            moves.append(Expose(*map(float, match.groups())))
    if not moves:
        return text
    job = MotionJob(machine, tuple(moves), passes, 'calibration')
    validate_moves(job)
    return "\n".join(_laser_header(job)) + "\n" + text


def gcode(job: Job | MotionJob) -> str:
    validate_moves(job)
    lines = [
        *_laser_header(job),
        f"; TraceCAM {job.title} - coordinates in mm; feed in mm/min; power in raw S units",
        "; Requires GRBL 1.1, $32=1, $31=0 and $30 matching max_power",
        f"; max_power={fmt(job.machine.max_power)}; passes={job.passes}",
        f"; maximum travel X={fmt(job.machine.max_travel_x)} Y={fmt(job.machine.max_travel_y)} mm",
        f"; elliptical spot diameters X={fmt(job.machine.laser_spot_x)} Y={fmt(job.machine.laser_spot_y)} mm",
        "; Set G54 work zero at the lower-left of the configured usable area.",
        "; Initial travel starts at the machine's current position (not shown in preview).",
        "M5", "S0", "G21", "G90", "G94", "G17", "G54", "G92.1",
    ]
    dynamic_active = False
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        xy = f"X{fmt(move.x)} Y{fmt(move.y)}"
        if isinstance(move, Expose):
            # Repeating M4 S0 drains Klipper's lookahead between powered moves.
            if not dynamic_active:
                lines.append(f"{job.machine.laser_mode} S0")
                dynamic_active = job.machine.laser_mode == "M4"
            lines.append(f"G1 {xy} F{fmt(move.feed)} S{fmt(move.power)}")
        else:
            dynamic_active = False
            motion = f"G0 {xy} S0" if move.feed is None else f"G1 {xy} F{fmt(move.feed)} S0"
            lines.extend(("M5", motion))
    lines.extend(("M5", "S0"))
    return "\n".join(lines) + "\n"


def svg(job: Job) -> str:
    validate_moves(job)
    width, height = job.machine.width, job.machine.height
    legend_height = 15 + 5 * len(job.samples)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-5 -5 {fmt(width + 10)} {fmt(height + legend_height + 10)}">',
        '<title>TraceCAM calibration: red exposure, dashed blue laser-off travel</title>',
        '<rect x="-5" y="-5" width="100%" height="100%" fill="white"/>',
        f'<rect width="{fmt(width)}" height="{fmt(height)}" fill="none" stroke="black" stroke-width="0.2"/>',
        f'<g transform="translate(0 {fmt(height)}) scale(1 -1)" fill="none">',
    ]
    rx, ry = job.machine.laser_spot_x / 2, job.machine.laser_spot_y / 2
    # Scaling a round-capped unit-radius stroke sweeps the configured ellipse
    # along each segment. Render beneath the unchanged movement centerlines.
    lines.append('<g id="burn-footprints" stroke="#ffb74d" stroke-width="2" stroke-linecap="round">')
    previous = None
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        if previous is not None and isinstance(move, Expose):
            x1, y1 = round(previous.x, 4) / rx, round(previous.y, 4) / ry
            x2, y2 = round(move.x, 4) / rx, round(move.y, 4) / ry
            lines.append(f'<path transform="scale({rx} {ry})" d="M {x1} {y1} L {x2} {y2}"/>')
        previous = move
    lines.append('</g><g id="movement-centerlines" stroke-width="0.05">')
    previous = None
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        if previous is not None:
            style = 'stroke="#c62828"' if isinstance(move, Expose) else 'stroke="#1565c0" stroke-dasharray="0.5 0.5"'
            lines.append(f'<line x1="{fmt(previous.x)}" y1="{fmt(previous.y)}" x2="{fmt(move.x)}" y2="{fmt(move.y)}" {style}/>')
        previous = move
    lines.append('</g></g><g font-family="sans-serif" font-size="2">')
    for sample in job.samples:
        lines.append(f'<text x="{fmt(sample.x)}" y="{fmt(height - sample.y + 2)}">#{sample.index}</text>')
    lines.append(f'<text x="0" y="{fmt(height + 5)}">Red: exposure. Blue: travel. +X right, +Y up. Initial travel unknown. Sample numbers and legend are preview only; enabled burned labels appear as exposure paths.</text>')
    lines.append(f'<text x="0" y="{fmt(height + 10)}">Orange: estimated burn footprint. Spot diameters X={fmt(2 * rx)}, Y={fmt(2 * ry)} mm.</text>')
    for index, sample in enumerate(job.samples):
        details = f'F{fmt(sample.feed)} mm/min, S{fmt(sample.power)}'
        if sample.feed_x is not None and (sample.feed_x != sample.feed_y or sample.power_x != sample.power_y):
            details = (f'X: F{fmt(sample.feed_x)} mm/min, S{fmt(sample.power_x)}; '
                       f'Y: F{fmt(sample.feed_y)} mm/min, S{fmt(sample.power_y)}')
        lines.append(f'<text x="0" y="{fmt(height + 15 + index * 5)}">#{sample.index}: {details}, {job.calibration.passes} pass(es)</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"
