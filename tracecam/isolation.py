"""Outline isolation using an axis-aligned elliptical laser footprint."""

from dataclasses import dataclass
import math

from shapely.affinity import scale
from shapely.geometry import LineString, box
from shapely.ops import unary_union
from shapely import STRtree, distance

from .core import Expose, MotionJob, Travel, number, validate_moves
from .gerber import TOLERANCE

RESOLUTION = 64
CONTOUR_TOLERANCE = 0.000025


def _contours(first_world, count, offset):
    """Share a simplified offset source without increasing the error budget."""
    yield first_world.simplify(CONTOUR_TOLERANCE, preserve_topology=True).normalize()
    if count > 1:
        # Split the existing allowance between source and final simplification.
        # Always offset this same source, never accumulate error lane by lane.
        source = first_world.simplify(CONTOUR_TOLERANCE/5, preserve_topology=True)
        for lane in range(1, count):
            yield source.buffer(lane*offset, quad_segs=RESOLUTION).simplify(
                CONTOUR_TOLERANCE*4/5, preserve_topology=True).normalize()


@dataclass(frozen=True)
class Isolation:
    board_x: float
    board_y: float
    board_width: float
    board_height: float
    origin_x: float
    origin_y: float
    feed: float
    power: float
    contour_count: int
    contour_offset: float
    passes: int = 1

    def __post_init__(self):
        for field in ('board_x', 'board_y', 'origin_x', 'origin_y'):
            number(field, getattr(self, field))
        for field in ('board_width', 'board_height', 'feed', 'power', 'contour_offset'):
            number(field, getattr(self, field), positive=True)
        if type(self.contour_count) is not int or not 1 <= self.contour_count <= 100:
            raise ValueError('contour_count must be an integer from 1 to 100')
        if self.contour_offset < 0.0001:
            raise ValueError('contour_offset must be at least 0.0001 mm (export precision)')
        if type(self.passes) is not int or not 1 <= self.passes <= 100:
            raise ValueError('passes must be an integer from 1 to 100')


@dataclass(frozen=True)
class Plan:
    job: MotionJob
    copper: object
    board: object
    paths: tuple
    footprint: object
    inaccessible: object
    issues: tuple
    contour_count: int
    geometry_issues: tuple = ()


def polygons(geometry):
    return [geometry] if geometry.geom_type == 'Polygon' else geometry.geoms


def _clearance_violation(line, copper_index, clearance):
    # Index filled polygons, not just boundaries: containment must also fail.
    candidates = copper_index.query(line, predicate='dwithin', distance=clearance)
    return bool(len(candidates) and
                (distance(line, copper_index.geometries.take(candidates)) < clearance).any())


def generate_isolation(copper, machine, settings, on_progress=None):
    progress = on_progress or (lambda value, stage: None)
    progress(10, 'Calculating laser clearance')
    s = settings
    if copper.outlines is not None and not copper.outlines.is_empty:
        raise ValueError('Artwork contains zero-width outlines. Preview is available, but isolation requires filled shapes or strokes with a width.')
    if s.power > machine.max_power:
        raise ValueError('isolation power exceeds machine max_power')
    board = box(s.board_x, s.board_y, s.board_x + s.board_width, s.board_y + s.board_height)
    if not box(0, 0, machine.width, machine.height).covers(board):
        raise ValueError('board exceeds machine work area')
    if not board.covers(copper.geometry):
        raise ValueError('copper exceeds explicit board bounds')
    rx, ry = machine.laser_spot_x / 2, machine.laser_spot_y / 2
    # In normalized coordinates the elliptical spot becomes a unit circle.
    normalized = scale(copper.geometry, xfact=1/rx, yfact=1/ry, origin=(0, 0))
    copper_index = STRtree(list(polygons(normalized)))
    clearance = 1 + TOLERANCE / min(rx, ry)
    # Account for imported curve error, offset polygon chords and 4-decimal
    # G-code rounding. Check distances again after rounding every endpoint.
    guard = (2 * TOLERANCE + 0.0001) / min(rx, ry)
    lanes = s.contour_count
    first_expansion = normalized.buffer((1 + guard) / math.cos(math.pi / (4 * RESOLUTION)),
                                       quad_segs=RESOLUTION)
    first_world = scale(first_expansion, xfact=rx, yfact=ry, origin=(0, 0))
    paths, normalized_paths, first_paths, moves = [], [], [], []
    issues = []
    for lane, expanded in enumerate(_contours(first_world, lanes, s.contour_offset)):
        progress(20 + int(40 * lane / lanes), f'Generating contour {lane + 1} of {lanes}')
        # Offsets and simplification are in physical millimeters after elliptical
        # compensation. Recheck clearance after rounding exported coordinates.
        rings = [ring for poly in polygons(expanded) for ring in (poly.exterior, *poly.interiors)]
        for ring in rings:
            coords = []
            for x, y in ring.coords:
                point = (round(x, 4), round(y, 4))
                if not coords or point != coords[-1]:
                    coords.append(point)
            if len(coords) < 4:
                issues.append('An isolation contour collapsed at export precision.')
                continue
            line = LineString(coords)
            norm_line = scale(line, xfact=1/rx, yfact=1/ry, origin=(0, 0))
            if _clearance_violation(norm_line, copper_index, clearance):
                issues.append('A rounded path is too close to protected copper.')
            # Exact bounds for a segment swept with an axis-aligned ellipse.
            x0, y0, x1, y1 = line.bounds
            if not board.covers(box(x0-rx, y0-ry, x1+rx, y1+ry)):
                issues.append('An isolation burn footprint exceeds board bounds; increase the board margin or reduce contour count/offset.')
            paths.append(line)
            normalized_paths.append(norm_line)
            if lane == 0:
                first_paths.append(norm_line)
            for _ in range(s.passes):
                moves.append(Travel(*coords[0]))
                moves.extend(Expose(x, y, s.feed, s.power) for x, y in coords[1:])
    if not moves:
        raise ValueError('no isolation paths could be generated')
    # A merged outer outline can hide an inaccessible gap between two pads,
    # or eliminate a small internal hole. Detect uncovered copper boundaries.
    # A round tool cannot reach a sharp concave corner. Allow the ordinary
    # right-angle corner fillet, but detect longer inaccessible recesses.
    # Topology checks separately catch even short gaps and disappearing holes.
    progress(60, 'Checking inaccessible copper')
    reachable = unary_union(first_paths).buffer(math.sqrt(2) * (1 + guard) + guard,
                                               quad_segs=RESOLUTION)
    missing = normalized.boundary.difference(reachable)
    inaccessible = scale(missing, xfact=rx, yfact=ry, origin=(0, 0))
    original_polygons = list(polygons(normalized))
    expanded_polygons = list(polygons(first_expansion))
    topology_changed = (len(expanded_polygons) < len(original_polygons) or
                        sum(len(p.interiors) for p in expanded_polygons) <
                        sum(len(p.interiors) for p in original_polygons))
    if not inaccessible.is_empty or topology_changed:
        issues.append('Some copper boundaries cannot be isolated with this spot size (narrow gaps or internal cutouts). Use a smaller measured spot or revise the artwork.')
    progress(70, 'Calculating burn area')
    footprint = scale(unary_union(normalized_paths).buffer(1, quad_segs=RESOLUTION),
                      xfact=rx, yfact=ry, origin=(0, 0))
    job = MotionJob(machine, tuple(moves), s.passes)
    geometry_issues = tuple(dict.fromkeys(issues))
    progress(75, 'Validating isolation paths')
    try:
        validate_moves(job)
    except ValueError as error:
        issues.append(str(error))
    return Plan(job, copper.geometry, board, tuple(paths), footprint,
                inaccessible, tuple(dict.fromkeys(issues)), lanes, geometry_issues)


def geometry_svg(geometry):
    if geometry.is_empty:
        return ''
    if geometry.geom_type == 'Polygon':
        rings = (geometry.exterior, *geometry.interiors)
        return '<path d="' + ' '.join('M ' + ' L '.join(f'{x:.6f},{y:.6f}' for x, y in r.coords) + ' Z' for r in rings) + '"/>'
    if geometry.geom_type in ('LineString', 'LinearRing'):
        return '<path d="M ' + ' L '.join(f'{x:.6f},{y:.6f}' for x, y in geometry.coords) + '"/>'
    return ''.join(geometry_svg(g) for g in geometry.geoms)


def preview(plan):
    from html import escape
    # Include rejected paths too, so an out-of-board diagnostic is visible.
    x0, y0, x1, y1 = unary_union([plan.board, plan.footprint]).bounds
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {max(150, x1-x0+4)} {y1-y0+24+4*len(plan.issues)}">',
             '<title>TraceCAM isolation routing</title><rect width="100%" height="100%" fill="white"/>',
             f'<g transform="translate({2-x0} {2+y1}) scale(1 -1)">']
    for name, geom, style in (
        ('board', plan.board, 'fill="none" stroke="black" stroke-width="0.1"'),
        ('copper', plan.copper, 'fill="#b87333" fill-rule="evenodd"'),
        ('burn-footprints', plan.footprint, 'fill="#ffb74d" fill-rule="evenodd"'),
        ('inaccessible', plan.inaccessible, 'fill="none" stroke="#d000b8" stroke-width="0.15"')):
        lines.append(f'<g id="{name}" {style}>{geometry_svg(geom)}</g>')
    lines.append('<g id="movement-centerlines" fill="none" stroke-width="0.03">')
    previous = None
    for move in plan.job.moves:
        if previous is not None:
            style = 'stroke="#c62828"' if isinstance(move, Expose) else 'stroke="#1565c0" stroke-dasharray="0.5 0.5"'
            lines.append(f'<path {style} d="M {previous.x},{previous.y} L {move.x},{move.y}"/>')
        previous = move
    lines.append('</g></g><g font-family="sans-serif" font-size="2">')
    labels = ['Isolation routing | +X right, +Y up | no mirroring',
              'Brown: copper. Orange: burn footprint. Red: exposure. Blue: laser-off travel. Magenta: inaccessible.',
              'Initial travel unknown. Unused copper remains. Dimensions in mm.',
              'G-code blocked: review issues below.' if plan.issues else 'Geometry checks passed; physical calibration still required.', *plan.issues]
    for i, label in enumerate(labels):
        lines.append(f'<text x="2" y="{y1-y0+6+4*i}">{escape(label)}</text>')
    return '\n'.join([*lines, '</g></svg>']) + '\n'
