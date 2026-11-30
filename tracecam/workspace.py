"""Aligned Gerber sources and mask-opening machining, independent of the UI."""

from .cancellation import checkpoint
from dataclasses import dataclass, replace
from pathlib import Path
import math

from shapely.affinity import translate, scale, rotate
from shapely.geometry import LineString, Point
from shapely.ops import unary_union, polygonize
from shapely.strtree import STRtree

from .core import MotionJob, Travel, Expose, number, validate_moves, path_exposures, validate_directional_power, validate_directional_feed
from .gerber import load_copper, TOLERANCE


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
    hatch_angle: float = 0
    opening_offset: float = 0
    finish_outline: bool = True
    interpretation: str = 'Openings'
    power_x: float | None = None
    power_y: float | None = None
    feed_x: float | None = None
    feed_y: float | None = None
    travel_feed: float = 600
    heat_adaptation: bool = False
    heat_target: float | None = None
    heat_response_time: float = 1.0
    heat_min_power: float | None = None
    heat_min_travel_feed: float = 60

    def __post_init__(self):
        validate_directional_power(self.power_x, self.power_y)
        validate_directional_feed(self.feed_x, self.feed_y)
        for key in ('origin_x', 'origin_y'):
            number(key, getattr(self, key))
        for key in ('feed', 'power', 'hatch_spacing', 'travel_feed'):
            number(key, getattr(self, key), positive=True)
        if round(self.travel_feed, 4) <= 0:
            raise ValueError('travel_feed is too small for export precision')
        if self.hatch_spacing < .001:
            raise ValueError('Hatch spacing must be at least 0.001 mm')
        for key in ('hatch_angle', 'opening_offset'):
            if type(getattr(self, key)) not in (int, float) or not math.isfinite(getattr(self, key)):
                raise ValueError(f'{key} must be finite')
        if type(self.passes) is not int or self.passes < 1:
            raise ValueError('passes must be a positive integer')
        if type(self.finish_outline) is not bool:
            raise ValueError('finish_outline must be a boolean')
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
    for group_index, (opening_index, region) in enumerate(regions):
        checkpoint()
        progress(20 + int(40 * group_index / len(regions)),
                 f'Filling area {group_index + 1} of {len(regions)}')
        outlines = tuple(line_parts(region.boundary)) if settings.finish_outline else ()
        fill = tuple(clearing_hatch(region, settings))
        if outlines:
            fill = tuple(trim_hatch_to_outline(fill, outlines, region, rx, ry))
        groups.append(ClearingGroup(opening_index, region,
                                   fill, outlines))
    moves = []
    heat_reports = []
    from .thermal import adapt_opening
    for group in groups:
        checkpoint()
        group_start = len(moves)
        first_path = True
        for path_index, path in enumerate((*group.fill, *group.outlines)):
            checkpoint()
            coords = []
            for x, y in path.coords:
                point = round(x, 4), round(y, 4)
                if not coords or point != coords[-1]:
                    coords.append(point)
            if len(coords) < 2:
                continue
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
    title = 'mask-removal' if inverted is None else 'inverted-clearing' if inverted else 'area-clearing'
    job = MotionJob(machine, tuple(moves), settings.passes, title, tuple(heat_reports))
    validate_moves(job)
    warnings = []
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


def trim_hatch_to_outline(paths, outlines, region, rx, ry):
    """Shorten fill ends by the spot radius, retaining geometric coverage.

    Normalize the elliptical spot to a unit circle. The inward offset of the
    outline supplies candidate endpoints, accounting for local boundary angle.
    Check rounded export coordinates against the combined fill and outline
    footprints. Update each accepted footprint before considering the next line
    so two trims cannot both rely on coverage that the other removes. Spatial
    queries limit the check to overlapping neighbors. The optional whole-job
    burn-footprint preview is still calculated separately.
    """
    def normalized_export(path):
        return LineString([(round(x, 4)/rx, round(y, 4)/ry) for x, y in path.coords])

    outline_burn = unary_union([normalized_export(path) for path in outlines]).buffer(1)
    normalized_region = scale(region, xfact=1/rx, yfact=1/ry, origin=(0, 0))
    # Leave a small geometric overlap for coordinate precision and buffer chords.
    margin = min(.1, (TOLERANCE + .0001)/min(rx, ry))
    inner = normalized_region.buffer(-(1-margin))
    area_tolerance = 1e-10 / (rx*ry)
    def covered(required, available):
        missing = required.difference(available)
        if missing.area <= area_tolerance:
            return True
        # Polygonal spot sweeps and rounded coordinates produce tiny edge
        # slivers. Bound their width in real millimeters by the same geometry
        # tolerance used during Gerber import and spot compensation.
        physical_missing = scale(missing, xfact=rx, yfact=ry, origin=(0, 0))
        physical_available = scale(available, xfact=rx, yfact=ry, origin=(0, 0))
        return physical_missing.difference(physical_available.buffer(TOLERANCE)).area <= 1e-10

    originals = [normalized_export(path) for path in paths]
    burns = [path.buffer(1) for path in originals]
    neighbors = STRtree(burns)
    result = list(paths)
    for index, (path, original) in enumerate(zip(paths, originals)):
        checkpoint()
        if original.length == 0:
            continue
        # The index uses original bounds; current footprints may have moved by
        # one export rounding step, so slightly expand the neighbor query.
        nearby = neighbors.query(burns[index].buffer(.0002/min(rx, ry)))
        other_burns = unary_union([burns[i] for i in nearby if i != index])
        required = burns[index].difference(outline_burn).difference(other_burns)
        # Interior lines retain their lattice positions even when neighbors
        # overlap them. Only lines outside the guide may be omitted.
        clipped = original.intersection(inner)
        parts = list(line_parts(clipped))
        if parts:
            distances = [original.project(Point(point)) for part in parts for point in (part.coords[0], part.coords[-1])]
            start, end = min(distances), max(distances)
        else:
            available = unary_union([outline_burn, other_burns])
            if covered(burns[index], available):
                burns[index] = LineString().buffer(1)
                result[index] = None
                continue
            # Keep a segment spanning the residual area that this line must
            # cover. Account for the spot radius at both ends, then let the
            # coverage check expand the segment if the local shape needs it.
            x0, y0 = original.coords[0]
            x1, y1 = original.coords[-1]
            angle = math.degrees(math.atan2(y1-y0, x1-x0))
            low, _, high, _ = rotate(required, -angle, origin=(x0, y0)).bounds
            start = min(original.length/2, max(0, low-x0+1-margin))
            end = max(original.length/2, min(original.length, high-x0-1+margin))
        for attempt in range(12):
            checkpoint()
            fraction = .5 ** attempt
            a = original.interpolate(start*fraction)
            b = original.interpolate(original.length - (original.length-end)*fraction)
            candidate = LineString([(round(a.x*rx, 4), round(a.y*ry, 4)),
                                    (round(b.x*rx, 4), round(b.y*ry, 4))])
            if candidate.length <= .0001:
                continue
            burn = normalized_export(candidate).buffer(1)
            if covered(required, unary_union([burn, outline_burn, other_burns])):
                burns[index] = burn
                result[index] = candidate
                break

    # Union-then-buffer (used by the preview) may differ slightly from unions
    # of individual polygonal buffers at noded intersections. Verify the final
    # combined footprint using that same construction and restore only paths
    # contributing to gaps wider than the existing geometry tolerance.
    outline_paths = [normalized_export(path) for path in outlines]
    baseline = unary_union(originals + outline_paths).buffer(1)
    for _ in range(3):
        checkpoint()
        combined = unary_union([normalized_export(path) for path in result if path is not None]
                               + outline_paths).buffer(1)
        missing = baseline.difference(combined)
        if covered(baseline, combined):
            yield from (path for path in result if path is not None)
            return
        restored = False
        for i in neighbors.query(missing):
            if result[i] is not paths[i] and originals[i].buffer(1).intersects(missing):
                result[i] = paths[i]
                restored = True
        if not restored:
            break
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
