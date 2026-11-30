"""Aligned Gerber sources and mask-opening machining, independent of the UI."""
from dataclasses import dataclass, replace
from pathlib import Path
import math

from shapely.affinity import translate, scale, rotate
from shapely.geometry import LineString
from shapely.ops import unary_union, polygonize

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

    def __post_init__(self):
        validate_directional_power(self.power_x, self.power_y)
        validate_directional_feed(self.feed_x, self.feed_y)
        for key in ('origin_x', 'origin_y'):
            number(key, getattr(self, key))
        for key in ('feed', 'power', 'hatch_spacing'):
            number(key, getattr(self, key), positive=True)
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


def line_parts(shape):
    if shape.geom_type in ('LineString', 'LinearRing'):
        if shape.length > .0001:
            yield LineString(shape.coords)
    elif hasattr(shape, 'geoms'):
        for part in shape.geoms:
            yield from line_parts(part)


def generate_mask(artwork, machine, settings, profile=None, on_progress=None, *, inverted=None, include_footprint=True):
    """Clear openings with spot-compensated hatch lines and optional perimeter."""
    progress = on_progress or (lambda value, stage: None)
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
    rx, ry = machine.laser_spot_x / 2, machine.laser_spot_y / 2
    # Cover curve approximation, buffer chords, and exported coordinate rounding.
    clearance = (1 + (TOLERANCE + .0001)/min(rx, ry)) / math.cos(math.pi/64)
    safe = scale(scale(openings, xfact=1/rx, yfact=1/ry, origin=(0, 0)).buffer(
        -clearance), xfact=rx, yfact=ry, origin=(0, 0))
    if safe.is_empty:
        raise ValueError('Clearing areas are too small for the configured laser spot.')
    rotated = rotate(safe, -settings.hatch_angle, origin=(0, 0))
    paths = []
    polygons = list(getattr(rotated, 'geoms', (rotated,)))
    # Hatch each disconnected opening separately, so small pads are not skipped.
    for polygon_index, polygon in enumerate(polygons):
        progress(20 + int(40 * polygon_index / len(polygons)),
                 f'Filling area {polygon_index + 1} of {len(polygons)}')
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
            y = y0 + (index + .5) * (y1-y0) / count
            for segment in line_parts(polygon.intersection(LineString([(x0-1, y), (x1+1, y)]))):
                segment = rotate(segment, settings.hatch_angle, origin=(0, 0))
                paths.append(LineString(list(segment.coords)[::(-1 if index % 2 else 1)]))
    if settings.finish_outline:
        paths.extend(line_parts(safe.boundary))
    moves = []
    for path in paths:
        coords = []
        for x, y in path.coords:
            point = round(x, 4), round(y, 4)
            if not coords or point != coords[-1]:
                coords.append(point)
        if len(coords) < 2:
            continue
        for _ in range(settings.passes):
            moves.append(Travel(*coords[0]))
            moves.extend(path_exposures(coords, settings.feed, settings.power, settings.power_x, settings.power_y, settings.feed_x, settings.feed_y))
    title = 'mask-removal' if inverted is None else 'inverted-clearing' if inverted else 'area-clearing'
    job = MotionJob(machine, tuple(moves), settings.passes, title)
    validate_moves(job)
    warnings = []
    lost = sum(1 for opening in getattr(openings, 'geoms', (openings,)) if not safe.intersects(opening))
    if lost:
        warnings.append(f'{lost} opening(s) are too small for the laser spot and were skipped.')
    footprint = None
    if include_footprint:
        progress(70, 'Calculating clearing burn footprint')
        footprint, coverage_warnings = clearing_footprint(job, openings)
        warnings.extend(coverage_warnings)
    progress(90, 'Clearing geometry checks complete')
    return job, openings, footprint, warnings


def clearing_footprint(job, openings):
    """Sweep the validated movements; called separately from path generation."""
    paths, points = [], []
    for move in job.moves:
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
