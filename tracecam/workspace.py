"""Aligned Gerber sources and mask-opening machining, independent of the UI."""

from .cancellation import checkpoint
from dataclasses import dataclass, replace
from pathlib import Path
import math

from shapely.affinity import translate, scale, rotate
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union, polygonize
from shapely import get_coordinates
from shapely.errors import GEOSException

from .core import MotionJob, Travel, Expose, number, validate_moves, path_exposures, validate_directional_power, validate_directional_feed
from .gerber import load_copper, TOLERANCE
from .microsteps import merge_short, short_count, short_warning


@dataclass(frozen=True)
class SourceLayer:
    name: str
    data: bytes
    artwork: object
    role: str
    color: str

    @classmethod
    def read(cls, name, data=None):
        data = Path(name).read_bytes() if data is None else data
        artwork = load_copper(data)
        function = ','.join(artwork.file_function).lower()
        suffix = Path(name).suffix.lower()
        role = ('mask' if 'soldermask' in function or suffix in ('.gts', '.gbs') else
                'copper' if 'copper' in function or suffix in ('.gtl', '.gbl') else
                'profile' if 'profile' in function or suffix == '.gko' else 'reference')
        color = {'mask': '#199b83', 'copper': '#bb7b42', 'profile': '#76889a', 'reference': '#8b78b8'}[role]
        return cls(Path(name).name, data, artwork, role, color)


def aligned_layers(sources, anchor, origin):
    dx, dy = origin[0] - anchor[0], origin[1] - anchor[1]
    return [replace(s.artwork, geometry=translate(s.artwork.geometry, dx, dy),
                    outlines=translate(s.artwork.outlines, dx, dy), translation=(dx, dy)) for s in sources]


def board_profile(sources, artworks, selected=None):
    profiles = []
    for index, (source, artwork) in enumerate(zip(sources, artworks)):
        if (selected is None and source.role != 'profile') or (selected is not None and index != selected):
            continue
        previous_count = len(profiles)
        lines = artwork.outlines
        polygons = list(polygonize(lines)) if lines is not None and not lines.is_empty else []
        if polygons:
            from shapely.geometry import Polygon
            profiles.extend(Polygon(p.exterior) for p in polygons)
        elif not artwork.geometry.is_empty:
            # Use the inner edge of finite-width outline strokes conservatively.
            parts = getattr(artwork.geometry, 'geoms', (artwork.geometry,))
            from shapely.geometry import Polygon
            for part in parts:
                if part.geom_type != 'Polygon':
                    continue
                if b'G36' in source.data:
                    profiles.append(part)
                elif part.interiors:
                    profiles.append(max((Polygon(ring) for ring in part.interiors), key=lambda p: p.area))
                elif selected is not None:
                    profiles.append(part)
        if len(profiles) == previous_count:
            raise ValueError(f'{source.name}: board profile must form a closed boundary.')
    if not profiles:
        return None
    board = profiles[0]
    for region in profiles[1:]:
        board = board.symmetric_difference(region)
    return board


@dataclass(frozen=True)
class MaskSettings:
    origin_x: float = 5
    origin_y: float = 5
    feed: float = 600
    power: float = 100
    passes: int = 1
    hatch_spacing: float = .01
    overlap_percent: float | None = None
    hatch_angle: float = 0
    opening_offset: float = 0
    finish_outline: bool = True
    interpretation: str = 'Openings'
    power_x: float | None = None
    power_y: float | None = None
    feed_x: float | None = None
    feed_y: float | None = None
    travel_feed: float = 600
    optimize_travel: bool = False
    heat_adaptation: bool = False
    heat_target: float | None = None
    heat_response_time: float = 1.0
    heat_min_power: float | None = None
    heat_min_travel_feed: float = 60

    def __post_init__(self):
        from .spacing import validate_overlap
        validate_overlap(self.overlap_percent)
        validate_directional_power(self.power_x, self.power_y)
        validate_directional_feed(self.feed_x, self.feed_y)
        for key in ('origin_x', 'origin_y'):
            number(key, getattr(self, key))
        for key in ('feed', 'power', 'travel_feed'):
            number(key, getattr(self, key), positive=True)
        if round(self.travel_feed, 4) <= 0:
            raise ValueError('travel_feed is too small for export precision')
        if self.overlap_percent is None:
            number('hatch_spacing', self.hatch_spacing, positive=True)
            if self.hatch_spacing < .001:
                raise ValueError('Hatch spacing must be at least 0.001 mm')
        for key in ('hatch_angle', 'opening_offset'):
            if type(getattr(self, key)) not in (int, float) or not math.isfinite(getattr(self, key)):
                raise ValueError(f'{key} must be finite')
        if type(self.passes) is not int or self.passes < 1:
            raise ValueError('passes must be a positive integer')
        if type(self.finish_outline) is not bool:
            raise ValueError('finish_outline must be a boolean')
        if type(self.optimize_travel) is not bool:
            raise ValueError('optimize_travel must be a boolean')
        if self.interpretation not in ('Auto', 'Openings', 'Mask material'):
            raise ValueError('Invalid mask interpretation')
        if type(self.heat_adaptation) is not bool:
            raise ValueError('heat_adaptation must be a boolean')
        for key in ('heat_response_time', 'heat_min_travel_feed'):
            number(key, getattr(self, key), positive=True)
        if round(self.heat_min_travel_feed, 4) <= 0:
            raise ValueError('Minimum cooling travel speed is too small for export precision')
        for key in ('heat_target', 'heat_min_power'):
            value = getattr(self, key)
            if value is not None:
                number(key, value, positive=True)
        if self.heat_adaptation:
            if self.heat_target is None or self.heat_min_power is None:
                raise ValueError('Enter a calibrated heating target and minimum effective power before enabling adaptation')
            minimum_power = math.ceil(self.heat_min_power*10000)/10000
            if minimum_power > min(self.power if p is None else p for p in (self.power_x, self.power_y)):
                raise ValueError('Minimum effective power cannot exceed either directional burn power')
            if math.ceil(self.heat_min_travel_feed*10000)/10000 > round(self.travel_feed, 4):
                raise ValueError('Minimum cooling travel speed cannot exceed within-opening travel speed')


def line_parts(shape):
    if shape.geom_type in ('LineString', 'LinearRing'):
        if shape.length > .0001:
            yield LineString(shape.coords)
    elif hasattr(shape, 'geoms'):
        for part in shape.geoms:
            yield from line_parts(part)


@dataclass(frozen=True)
class ClearingGroup:
    """One opening's compensated pieces and paths, kept together for execution."""
    opening_index: int
    region: object
    fill: tuple
    outlines: tuple


def _rounded_points(path):
    coords = []
    for x, y in path.coords:
        point = round(x, 4), round(y, 4)
        if not coords or point != coords[-1]:
            coords.append(point)
    return coords


def _merged_outline(path, opening, region, rx, ry, step):
    points = _rounded_points(path)
    for limit in (step/2, min(step/2, TOLERANCE)):
        candidate = merge_short(points, step, limit)
        if len(candidate) >= len(points):
            return path
        if len(candidate) < 4:
            continue
        line = LineString(candidate)
        # Inward shortcuts can uncover the pad edge. Retain the existing
        # hatch coverage tolerance even when a larger step would allow more.
        if not line.is_ring or region.buffer(-TOLERANCE).intersects(line):
            continue
        # The normalized centerline must fit one full spot radius inside the
        # opening, including along the boundary of any hole.
        safe = scale(opening, xfact=1/rx, yfact=1/ry, origin=(0, 0))
        center = scale(line, xfact=1/rx, yfact=1/ry, origin=(0, 0))
        if safe.covers(center) and safe.boundary.distance(center) >= 1:
            return line
    return path


def generate_mask(artwork, machine, settings, profile=None, on_progress=None, *, inverted=None, include_footprint=True):
    """Clear openings with spot-compensated hatch lines and optional perimeter."""
    progress = on_progress or (lambda value, stage: None)
    checkpoint()
    progress(10, 'Preparing clearing area')
    if settings.power > machine.max_power:
        raise ValueError('Clearing power exceeds machine max_power')
    validate_directional_power(settings.power_x, settings.power_y, machine.max_power)
    interpretation = ('Mask material' if inverted else 'Openings') if inverted is not None else settings.interpretation
    if interpretation == 'Auto':
        if 'Soldermask' not in artwork.file_function:
            raise ValueError('Unknown mask layer type. Choose Openings or Mask material explicitly.')
        interpretation = 'Openings' if artwork.file_polarity.lower() == 'negative' else 'Mask material'
    openings = artwork.geometry
    if interpretation == 'Mask material':
        if profile is None or profile.is_empty:
            raise ValueError('Choose a closed boundary layer for inverted clearing.')
        openings = profile.difference(openings)
    if settings.opening_offset:
        openings = openings.buffer(settings.opening_offset)
    if profile is not None:
        openings = openings.intersection(profile)
    if openings.is_empty:
        raise ValueError('The selected artwork has no area to clear.')
    x0, y0, _, _ = openings.bounds
    if x0 < 0 or y0 < 0:
        raise ValueError(
            f'The Gerber has a negative position (minimum X={x0:.6g}, Y={y0:.6g} mm). '
            'The Gerber position must use positive X/Y coordinates (zero is allowed). '
            'Increase Artwork origin X and/or Artwork origin Y until the entire machining area is at or above zero.')
    rx, ry = machine.laser_spot_x / 2, machine.laser_spot_y / 2
    # Cover curve approximation, buffer chords, and exported coordinate rounding.
    clearance = (1 + (TOLERANCE + .0001)/min(rx, ry)) / math.cos(math.pi/64)
    # Assign identity before compensation: erosion may split a single opening.
    opening_parts = list(getattr(openings, 'geoms', (openings,)))
    regions = []
    for index, opening in enumerate(opening_parts):
        checkpoint()
        region = scale(scale(opening, xfact=1/rx, yfact=1/ry, origin=(0, 0)).buffer(
            -clearance), xfact=rx, yfact=ry, origin=(0, 0))
        regions.append((index, region))
    lost = sum(region.is_empty for _, region in regions)
    regions = [(index, region) for index, region in regions if not region.is_empty]
    if not regions:
        raise ValueError('Clearing areas are too small for the configured laser spot.')
    groups = []
    hatch_warnings = []
    for group_index, (opening_index, region) in enumerate(regions):
        checkpoint()
        progress(20 + int(40 * group_index / len(regions)),
                 f'Filling area {group_index + 1} of {len(regions)}')
        outlines = tuple(line_parts(region.boundary)) if settings.finish_outline else ()
        # Hatch endpoints depend on the area swept by the final outlines.
        if machine.xy_step:
            outlines = tuple(_merged_outline(path, opening_parts[opening_index], region, rx, ry,
                                             machine.xy_step) for path in outlines)
        fill = clearing_fill(region, outlines, settings, rx, ry)
        if not fill:
            alternate = replace(settings, hatch_angle=(settings.hatch_angle + 90) % 360)
            fill = clearing_fill(region, outlines, alternate, rx, ry)
            if fill:
                hatch_warnings.append(
                    f'Opening {opening_index+1}: no usable hatch lines at {settings.hatch_angle:g} degrees; '
                    f'used the perpendicular direction ({alternate.hatch_angle:g} degrees).')
        groups.append(ClearingGroup(opening_index, region,
                                   fill, outlines))
    moves = []
    heat_reports = []
    short_moves = 0
    blocks = []
    from .thermal import adapt_opening
    for group in groups:
        checkpoint()
        group_start = len(moves)
        first_path = True
        for path_index, path in enumerate((*group.fill, *group.outlines)):
            checkpoint()
            coords = _rounded_points(path)
            if len(coords) < 2:
                continue
            short_moves += short_count(coords, machine.xy_step)
            if path_index >= len(group.fill) and not first_path:
                coords = outline_start_after(coords, (moves[-1].x, moves[-1].y))
            for _ in range(settings.passes):
                checkpoint()
                moves.append(Travel(*coords[0], None if first_path else settings.travel_feed))
                first_path = False
                moves.extend(path_exposures(coords, settings.feed, settings.power, settings.power_x, settings.power_y, settings.feed_x, settings.feed_y))
        if len(moves) > group_start:
            adjusted, report = adapt_opening(moves[group_start:], group.opening_index,
                                            opening_parts[group.opening_index], machine, settings)
            moves[group_start:] = adjusted
            heat_reports.append(report)
            blocks.append(tuple(adjusted))
    travel_report = None
    if settings.optimize_travel:
        from .routing import optimize_pad_order
        progress(65, 'Optimizing between-pad travel')
        order, travel_report = optimize_pad_order(blocks, [r.opening_index for r in heat_reports])
        moves = [move for index in order for move in blocks[index]]
        heat_reports = [heat_reports[index] for index in order]
    title = 'mask-removal' if inverted is None else 'inverted-clearing' if inverted else 'area-clearing'
    job = MotionJob(machine, tuple(moves), settings.passes, title, tuple(heat_reports), travel_report)
    validate_moves(job)
    warnings = list(hatch_warnings)
    if short_moves:
        warnings.append(short_warning(short_moves, machine.xy_step))
    if settings.heat_adaptation:
        for report in heat_reports:
            if not report.target_met:
                warnings.append(f'Opening {report.opening_index+1}: estimated heating remains above target '
                                'at the minimum power and cooling travel speed; review before burning.')
    if lost:
        warnings.append(f'{lost} opening(s) are too small for the laser spot and were skipped.')
    footprint = None
    if include_footprint:
        progress(70, 'Calculating clearing burn footprint')
        footprint, coverage_warnings = clearing_footprint(job, openings)
        warnings.extend(coverage_warnings)
    progress(90, 'Clearing geometry checks complete')
    return job, openings, footprint, warnings


def clearing_fill(region, outlines, settings, rx, ry):
    """Place a regular safe grid, then plan its burns from outline residuals."""
    checkpoint()
    if settings.overlap_percent is not None:
        from .spacing import spot_spacing
        settings = replace(settings, hatch_spacing=spot_spacing(2*rx, 2*ry, settings.hatch_angle,
                                                               settings.overlap_percent))
    fill = tuple(clearing_hatch(region, settings))
    if outlines:
        fill = tuple(outline_residual_fill(fill, outlines, region, rx, ry))
    return tuple(path for path in fill
                 if len({(round(x, 4), round(y, 4)) for x, y in path.coords}) > 1)


def outline_start_after(coords, previous):
    """Start a closed outline at its farthest vertex from the previous burn.

    Rotating rounded vertices preserves every directed segment exactly. The
    farthest point on a straight segment is an endpoint, so no interpolation or
    additional geometry is needed. Ties retain the first vertex in ring order.
    Select once per outline; repetitions retain their existing per-path order.
    """
    if len(coords) < 4 or coords[0] != coords[-1]:
        return coords
    ring = coords[:-1]
    start = max(range(len(ring)), key=lambda i:
                (ring[i][0]-previous[0])**2 + (ring[i][1]-previous[1])**2)
    return ring[start:] + ring[:start] + [ring[start]]


def outline_residual_fill(paths, outlines, region, rx, ry):
    """Plan hatch endpoints from the area left uncovered by the outline.

    In spot-normalized coordinates the ellipse is a unit circle. Split the
    residual into nearest-row strips, then solve capsule endpoint constraints
    directly for each strip's vertices. No iterative inset/gap search is used.
    The supplied paths define the regular grid and safe, hole-clipped limits.
    """
    checkpoint()
    def normalized_export(path):
        return LineString([(round(x, 4)/rx, round(y, 4)/ry) for x, y in path.coords])

    outline_paths = [normalized_export(path) for path in outlines]
    outline_burn = unary_union(outline_paths).buffer(1)
    normalized_region = scale(region, 1/rx, 1/ry, origin=(0, 0))
    # Outside the compensated center region, reachable area is already covered
    # by its boundary sweep. Unreachable artwork corners remain footprint warnings.
    residual = normalized_region.difference(outline_burn)
    if residual.is_empty or not paths:
        return

    # Align the normalized spot with the parallel hatch rows. Keep the original
    # direction and grid; only the two endpoints are calculated from the residual.
    reference = scale(paths[0], 1/rx, 1/ry, origin=(0, 0))
    (x0, y0), (x1, y1) = reference.coords[0], reference.coords[-1]
    angle = math.degrees(math.atan2(y1-y0, x1-x0))
    target = rotate(residual, -angle, origin=(0, 0))
    lines = [rotate(scale(path, 1/rx, 1/ry, origin=(0, 0)), -angle, origin=(0, 0))
             for path in paths]
    rows = sorted({round((line.coords[0][1]+line.coords[-1][1])/2, 9) for line in lines})
    row_index = {y: i for i, y in enumerate(rows)}
    # An inscribed circle accounts for polygonal spot approximation and the
    # maximum displacement caused by four-decimal export rounding.
    radius = max(0, math.cos(math.pi/64) - math.hypot(.00005/rx, .00005/ry))
    originals = [normalized_export(path) for path in paths]
    result = []
    for path, line in zip(paths, lines):
        checkpoint()
        left, _, right, _ = line.bounds
        y = round((line.coords[0][1]+line.coords[-1][1])/2, 9)
        index = row_index[y]
        low = max(y-radius, (rows[index-1]+y)/2) if index else y-radius
        high = min(y+radius, (rows[index+1]+y)/2) if index+1 < len(rows) else y+radius
        # Clip to the original segment's capsule as well as its row strip so
        # hatch fragments across holes cannot acquire each other's work.
        needed = target.intersection(box(left-radius, low, right+radius, high))
        needed = needed.intersection(line.buffer(radius))
        if needed.is_empty:
            continue
        start, end = math.inf, -math.inf
        for vertex_index, (x, v) in enumerate(get_coordinates(needed)):
            if vertex_index % 256 == 0:
                checkpoint()
            cap = math.sqrt(max(0, radius*radius - (v-y)**2))
            start = min(start, x+cap)
            end = max(end, x-cap)
        # The extrema occur at polygon vertices: x+sqrt(r²-y²) is concave,
        # and x-sqrt(r²-y²) is convex on every polygon edge.
        start, end = max(left, min(start, right)), min(right, max(end, left))
        if start >= end:
            # A tiny residual can fit under one spot. Emit a short moving burn,
            # not a zero-length exposure, within the safe original segment.
            midpoint = (start+end)/2
            half = .0001/min(rx, ry)
            start, end = max(left, midpoint-half), min(right, midpoint+half)
        candidate = scale(rotate(LineString([(start, y), (end, y)]), angle,
                                 origin=(0, 0)), rx, ry, origin=(0, 0))
        candidate = LineString([(round(x, 4), round(y, 4)) for x, y in candidate.coords])
        if candidate.length > .0001:
            result.append(candidate)

    # Verify the exported result once. Preserve existing intentional wide-spacing
    # gaps; do not claim to fill area that the original grid could not reach.
    # Ambiguous numeric geometry or coverage loss conservatively retains the
    # original safe paths, never a trial-and-error sequence of endpoint insets.
    baseline = unary_union(originals + outline_paths).buffer(1)
    combined = unary_union([normalized_export(path) for path in result] + outline_paths).buffer(1)
    try:
        missing = scale(baseline.difference(combined), rx, ry, origin=(0, 0))
        available = scale(combined, rx, ry, origin=(0, 0))
        if missing.difference(available.buffer(TOLERANCE)).area <= 1e-10:
            yield from result
            return
    except GEOSException:
        pass
    yield from paths


def clearing_hatch(region, settings):
    """Yield centered hatch lines in the positive direction of the hatch angle."""
    rotated = rotate(region, -settings.hatch_angle, origin=(0, 0))
    polygons = list(getattr(rotated, 'geoms', (rotated,)))
    # Hatch each disconnected opening separately, so small pads are not skipped.
    for polygon in polygons:
        checkpoint()
        x0, y0, x1, y1 = polygon.bounds
        # Ignore a tiny excess over a whole number of hatch intervals rather
        # than adding an entire extra burn line. Keep the original region and
        # centered placement; this does not shrink the pad or its outline.
        # Limit the allowance to one export coordinate step (0.0001 mm) and
        # 1% of spacing so fine hatches cannot lose a significant interval.
        count_tolerance = min(.0001, settings.hatch_spacing * .01)
        count = max(1, math.ceil(((y1-y0) - count_tolerance) / settings.hatch_spacing))
        if count > 2_000_000:
            raise ValueError('Clearing hatch is too large; increase hatch spacing or reduce the area.')
        for index in range(count):
            checkpoint()
            y = y0 + (index + .5) * (y1-y0) / count
            for segment in line_parts(polygon.intersection(LineString([(x0-1, y), (x1+1, y)]))):
                # Normalize in hatch coordinates, including fragments around holes.
                if segment.coords[0][0] > segment.coords[-1][0]:
                    segment = LineString(list(segment.coords)[::-1])
                segment = rotate(segment, settings.hatch_angle, origin=(0, 0))
                yield segment


def clearing_footprint(job, openings):
    """Sweep the validated movements; called separately from path generation."""
    paths, points = [], []
    for move in job.moves:
        checkpoint()
        if isinstance(move, Travel):
            if len(points) > 1:
                paths.append(LineString(points))
            points = [(move.x, move.y)]
        else:
            points.append((move.x, move.y))
    if len(points) > 1:
        paths.append(LineString(points))
    rx, ry = job.machine.laser_spot_x/2, job.machine.laser_spot_y/2
    footprint = scale(scale(unary_union(paths), xfact=1/rx, yfact=1/ry, origin=(0, 0)).buffer(1),
                      xfact=rx, yfact=ry, origin=(0, 0))
    missed = openings.difference(footprint)
    warnings = []
    if missed.area > max(.00001, openings.area * .01):
        warnings.append('Some opening area cannot be cleared with these spot/fill settings; inspect the burn footprint.')
    return footprint, warnings
