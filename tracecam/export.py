"""Render the same validated movements as GRBL G-code and SVG."""

from .cancellation import checkpoint

from .core import Expose, Job, validate_moves


def fmt(value):
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def gcode(job: Job) -> str:
    validate_moves(job)
    lines = [
        f"; TraceCAM {job.title} - coordinates in mm; feed in mm/min; power in raw S units",
        "; Requires GRBL 1.1, $32=1, $31=0 and $30 matching max_power",
        f"; max_power={fmt(job.machine.max_power)}; passes={job.passes}",
        f"; maximum travel X={fmt(job.machine.max_travel_x)} Y={fmt(job.machine.max_travel_y)} mm",
        f"; elliptical spot diameters X={fmt(job.machine.laser_spot_x)} Y={fmt(job.machine.laser_spot_y)} mm",
        "; Set G54 work zero at the lower-left of the configured usable area.",
        "; Initial travel starts at the machine's current position (not shown in preview).",
        "M5", "S0", "G21", "G90", "G94", "G17", "G54", "G92.1",
    ]
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        xy = f"X{fmt(move.x)} Y{fmt(move.y)}"
        if isinstance(move, Expose):
            lines.extend((f"{job.machine.laser_mode} S0", f"G1 {xy} F{fmt(move.feed)} S{fmt(move.power)}"))
        else:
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
