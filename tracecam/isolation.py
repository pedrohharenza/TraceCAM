"""Outline isolation using an axis-aligned elliptical laser footprint."""

from .cancellation import checkpoint

from dataclasses import dataclass, replace
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import math
import os
import numpy as np

from shapely.affinity import scale
from shapely.geometry import LineString, box
from shapely.ops import unary_union
from shapely import STRtree, distance, simplify, get_num_coordinates, get_coordinates

from .core import Expose, MotionJob, Travel, number, validate_moves, path_exposures, validate_directional_power, validate_directional_feed
from .gerber import TOLERANCE
from .microsteps import merge_short, short_count, short_warning
from .spacing import validate_overlap, spot_spacing

RESOLUTION = 64
CONTOUR_TOLERANCE = 0.000025


def _offset_contour(source, lane, offset, tolerance=CONTOUR_TOLERANCE):
    checkpoint()
    # The ufunc API scales better across workers than Shapely 2.2's scalar
    # geometry method; retain the same tolerance and topology preservation.
    return simplify(source.buffer(lane*offset, quad_segs=RESOLUTION),
        tolerance*4/5, preserve_topology=True).normalize()


def _contours(first_world, count, offset, *, workers=None, tolerance=CONTOUR_TOLERANCE):
    """Calculate independent offsets concurrently, yielding in lane order."""
    yield first_world.simplify(tolerance, preserve_topology=True).normalize()
    if count > 1:
        # Split the existing allowance between source and final simplification.
        # Always offset this same source, never accumulate error lane by lane.
        source = first_world.simplify(tolerance/5, preserve_topology=True)
        workers = min(count-1, max(1, workers if workers is not None else min(4, os.cpu_count() or 1)))
        if workers == 1:
            for lane in range(1, count):
                checkpoint()
                yield _offset_contour(source, lane, offset, tolerance)
            return
        # Shapely releases the GIL in these geometry operations. Share only
        # immutable geometry, and cap pending results for large contour counts.
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='contour') as pool:
            lanes = iter(range(1, count))
            pending = deque(pool.submit(copy_context().run, _offset_contour, source, next(lanes), offset, tolerance)
                            for _ in range(workers))
            try:
                while pending:
                    checkpoint()
                    contour = pending.popleft().result()
                    checkpoint()
                    lane = next(lanes, None)
                    if lane is not None:
                        pending.append(pool.submit(copy_context().run, _offset_contour, source, lane, offset, tolerance))
                    yield contour
            finally:
                for future in pending:
                    future.cancel()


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
    contour_offset: float = .005
    passes: int = 1
    path_tolerance: float = 0.0005
    power_x: float | None = None
    power_y: float | None = None
    feed_x: float | None = None
    feed_y: float | None = None
    overlap_percent: float | None = None
    etching_compensation: float = 0

    def __post_init__(self):
        validate_overlap(self.overlap_percent)
        validate_directional_power(self.power_x, self.power_y)
        validate_directional_feed(self.feed_x, self.feed_y)
        number('path_tolerance', self.path_tolerance)
        number('etching_compensation', self.etching_compensation)
        for field in ('board_x', 'board_y', 'origin_x', 'origin_y'):
            number(field, getattr(self, field))
        for field in ('board_width', 'board_height', 'feed', 'power'):
            number(field, getattr(self, field), positive=True)
        if type(self.contour_count) is not int or not 1 <= self.contour_count <= 999:
            raise ValueError('contour_count must be an integer from 1 to 999')
        if self.overlap_percent is None:
            number('contour_offset', self.contour_offset, positive=True)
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
    warnings: tuple = ()


def polygons(geometry):
    return [geometry] if geometry.geom_type == 'Polygon' else geometry.geoms


def _clearance_violation(line, copper_index, clearance):
    # Index filled polygons, not just boundaries: containment must also fail.
    candidates = copper_index.query(line, predicate='dwithin', distance=clearance)
    return bool(len(candidates) and
                (distance(line, copper_index.geometries.take(candidates)) < clearance).any())


def _rounded_ring_coordinates(ring):
    # Keep Python's exact decimal rounding semantics (np.round differs at ties).
    # Bulk extraction and filtering avoid per-point Shapely access and deduping.
    coordinates = np.asarray([(round(x, 4), round(y, 4))
                              for x, y in get_coordinates(ring).tolist()], dtype=float).reshape(-1, 2)
    keep = np.ones(len(coordinates), dtype=bool)
    keep[1:] = np.any(coordinates[1:] != coordinates[:-1], axis=1)
    return coordinates[keep]


def _checked_path(coords, rx, ry, copper_index, clearance, board):
    line = LineString(coords)
    normalized = scale(line, xfact=1/rx, yfact=1/ry, origin=(0, 0))
    copper_bad = _clearance_violation(normalized, copper_index, clearance)
    x0, y0, x1, y1 = line.bounds
    bounds_bad = not board.covers(box(x0-rx, y0-ry, x1+rx, y1+ry))
    if bounds_bad and not board.equals(board.envelope):
        normalized_board = scale(board, xfact=1/rx, yfact=1/ry, origin=(0, 0))
        bounds_bad = not normalized_board.covers(normalized) or normalized_board.boundary.distance(normalized) < 1
    return coords, line, normalized, copper_bad, bounds_bad


def _optimized_path(coords, tolerance, rx, ry, copper_index, clearance, board):
    """Simplify a rounded reference, retaining the original if checks fail.

    Reserve the worst-case endpoint rounding displacement from the error
    budget. Douglas-Peucker's segment deviation plus that displacement bounds
    the change from the original exported polyline, including between vertices.
    """
    rounding_error = math.sqrt(2) * 0.00005
    if tolerance > rounding_error and len(coords) > 4:
        reference = LineString(coords)
        if reference.is_ring:
            for factor in (1, .5, .25):
                budget = tolerance * factor - rounding_error
                if budget <= 0:
                    break
                candidate = _rounded_ring_coordinates(simplify(reference, budget, preserve_topology=True))
                if not 4 <= len(candidate) < len(coords):
                    continue
                checked = _checked_path(candidate, rx, ry, copper_index, clearance, board)
                if checked[1].is_ring and not checked[3] and not checked[4]:
                    return checked
    return _checked_path(coords, rx, ry, copper_index, clearance, board)


def _step_checked_path(coords, step, tolerance, rx, ry, copper_index, clearance, board):
    checks = rx, ry, copper_index, clearance, board
    baseline = _optimized_path(coords, tolerance, *checks)
    if not step:
        return baseline, 0
    points = baseline[0].tolist()
    count = short_count(points, step)
    if not count or not tolerance or not baseline[1].is_ring:
        return baseline, count
    # Reserve the existing simplifier's entire allowance. If it has already
    # spent half a step, search directly on the original rounded vertices.
    budget = step/2
    if baseline[0] is not coords:
        if tolerance < budget:
            budget -= tolerance
        else:
            points = coords.tolist()
    for limit in (budget, budget/2, budget/4, min(budget/8, TOLERANCE)):
        candidate = merge_short(points, step, limit)
        remaining = short_count(candidate, step)
        if remaining >= count:
            break
        if len(candidate) < 4:
            continue
        checked = _checked_path(np.asarray(candidate), *checks)
        if checked[1].is_ring and not checked[3] and not checked[4]:
            return checked, remaining
    return baseline, count


def _validate_generated_paths(job, paths, feed, power):
    """Batch-check the rounded paths used to construct this uniform-process job.

    Only for generate_isolation: every path starts with Travel and then exposes
    all its remaining vertices, with the same feed/power on every pass. Public
    jobs, cached edits and exports continue through the general validator.
    """
    try:
        number('feed', feed, positive=True)
        number('power', power, positive=True)
    except ValueError:
        validate_moves(job)
        return
    coordinates, path_indices = get_coordinates(paths, return_index=True)
    machine = job.machine
    valid = bool(len(coordinates) and np.isfinite(coordinates).all())
    if valid:
        lower = coordinates.min(axis=0).tolist()
        upper = coordinates.max(axis=0).tolist()
        for axis, limit, travel, diameter in (
                (0, machine.width, machine.max_travel_x, machine.laser_spot_x),
                (1, machine.height, machine.max_travel_y, machine.laser_spot_y)):
            # Every vertex participates in an exposed segment. Check the same
            # endpoint arithmetic as validate_moves, including travel limits.
            valid &= (lower[axis] >= 0 and upper[axis] <= limit and upper[axis] <= travel
                      and lower[axis]-diameter/2 >= 0 and upper[axis]+diameter/2 <= limit)
        collapsed = ((path_indices[1:] == path_indices[:-1]) &
                     np.all(coordinates[1:] == coordinates[:-1], axis=1))
        valid &= not bool(collapsed.any())
    valid &= (round(feed, 4) > 0 and round(power, 4) > 0 and
              power <= machine.max_power and round(power, 4) <= machine.max_power)
    if not valid:
        # Preserve the original first-failure ordering and diagnostic wording.
        validate_moves(job)


def _inaccessible_copper(first_paths, normalized, first_expansion, guard, rx, ry):
    # Detect hidden gaps and vanished holes, allowing ordinary corner fillets.
    reachable = unary_union(first_paths).buffer(math.sqrt(2) * (1 + guard) + guard,
                                               quad_segs=RESOLUTION)
    missing = normalized.boundary.difference(reachable)
    inaccessible = scale(missing, xfact=rx, yfact=ry, origin=(0, 0))
    original_polygons = list(polygons(normalized))
    expanded_polygons = list(polygons(first_expansion))
    topology_changed = (len(expanded_polygons) < len(original_polygons) or
                        sum(len(p.interiors) for p in expanded_polygons) <
                        sum(len(p.interiors) for p in original_polygons))
    return inaccessible, topology_changed


def _path_groups(paths, count):
    """Partition whole paths spatially, balancing coordinate counts."""
    records = []
    for path in paths:
        checkpoint()
        x0, y0, x1, y1 = path.bounds
        records.append(((x0+x1)/2, (y0+y1)/2, int(get_num_coordinates(path)), path))

    def split(items, groups):
        if groups == 1:
            return [[item[3] for item in items]]
        axis = max(range(2), key=lambda a: max(item[a] for item in items)-min(item[a] for item in items))
        items.sort(key=lambda item: item[axis])
        left_groups = groups//2
        target = sum(item[2] for item in items)*left_groups/groups
        accumulated, middle = 0, 0
        while middle < len(items) and accumulated < target:
            accumulated += items[middle][2]
            middle += 1
        middle = max(left_groups, min(middle, len(items)-(groups-left_groups)))
        return split(items[:middle], left_groups) + split(items[middle:], groups-left_groups)

    return split(records, min(count, len(records))) if records else []


def _buffer_paths(paths):
    return unary_union(paths).buffer(1, quad_segs=RESOLUTION)


def _burn_footprint(normalized_paths, rx, ry, *, workers=None):
    if workers is None:
        # Small jobs cannot amortize partitioning, worker startup and merging.
        workers = min(4, os.cpu_count() or 1) if sum(
            int(get_num_coordinates(path)) for path in normalized_paths) >= 20000 else 1
    workers = min(max(1, workers), max(1, len(normalized_paths)))
    if workers == 1:
        footprint = _buffer_paths(normalized_paths)
    else:
        groups = _path_groups(normalized_paths, workers)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='footprint-group') as pool:
            footprint = unary_union(list(pool.map(_buffer_paths, groups)))
    return scale(footprint, xfact=rx, yfact=ry, origin=(0, 0))


def _finish_geometry(first_paths, normalized_paths, normalized, first_expansion,
                     guard, rx, ry, progress, *, parallel=True):
    if not parallel:
        inaccessible, changed = _inaccessible_copper(first_paths, normalized, first_expansion, guard, rx, ry)
        progress(70, 'Calculating burn area')
        return inaccessible, changed, _burn_footprint(normalized_paths, rx, ry)
    # Paths are complete and read-only. Keep callbacks on the calling thread,
    # join both calculations before validation, and propagate worker failures.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='burn-footprint') as pool:
        footprint = pool.submit(_burn_footprint, normalized_paths, rx, ry)
        inaccessible, changed = _inaccessible_copper(first_paths, normalized, first_expansion, guard, rx, ry)
        progress(70, 'Finishing burn area')
        return inaccessible, changed, footprint.result()


def with_burn_footprint(plan):
    """Return a completed snapshot without changing paths or validation results."""
    if plan.footprint is not None:
        return plan
    rx, ry = plan.job.machine.laser_spot_x/2, plan.job.machine.laser_spot_y/2
    normalized_paths = [scale(path, xfact=1/rx, yfact=1/ry, origin=(0, 0)) for path in plan.paths]
    return replace(plan, footprint=_burn_footprint(normalized_paths, rx, ry))


def generate_isolation(copper, machine, settings, on_progress=None, *, include_footprint=True, board=None):
    progress = on_progress or (lambda value, stage: None)
    checkpoint()
    progress(10, 'Calculating laser clearance')
    s = settings
    if copper.outlines is not None and not copper.outlines.is_empty:
        raise ValueError('Artwork contains zero-width outlines. Preview is available, but isolation requires filled shapes or strokes with a width.')
    if s.power > machine.max_power:
        raise ValueError('isolation power exceeds machine max_power')
    validate_directional_power(s.power_x, s.power_y, machine.max_power)
    if board is None:
        board = box(s.board_x, s.board_y, s.board_x + s.board_width, s.board_y + s.board_height)
    if not box(0, 0, machine.width, machine.height).covers(board):
        raise ValueError('board exceeds machine work area')
    if not board.covers(copper.geometry):
        raise ValueError('copper exceeds explicit board bounds')
    protected = copper.geometry
    compensation_changed_topology = False
    if s.etching_compensation:
        # Apply physical millimeters before spot normalization: compensation
        # is isotropic even when the laser spot is elliptical.
        protected = protected.buffer(s.etching_compensation, quad_segs=RESOLUTION)
        if not board.covers(protected):
            raise ValueError('Etching compensation extends protected copper beyond the board; reduce compensation or increase the board margin.')
        original_parts, protected_parts = list(polygons(copper.geometry)), list(polygons(protected))
        compensation_changed_topology = (
            len(protected_parts) < len(original_parts) or
            sum(len(p.interiors) for p in protected_parts) < sum(len(p.interiors) for p in original_parts))
    rx, ry = machine.laser_spot_x / 2, machine.laser_spot_y / 2
    # In normalized coordinates the elliptical spot becomes a unit circle.
    normalized = scale(protected, xfact=1/rx, yfact=1/ry, origin=(0, 0))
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
    collapsed_rings = []
    short_moves = 0
    if s.overlap_percent is None:
        contours = _contours(first_world, lanes, s.contour_offset)
    else:
        # In spot-normalized space one diameter is 2. Offsetting there makes
        # every contour separation follow the elliptical footprint, including
        # diagonal edges and curves. Keep the original first copper clearance.
        spot_spacing(2*rx, 2*ry, 0 if ry <= rx else 90, s.overlap_percent, .0001)
        contours = (scale(shape, xfact=rx, yfact=ry, origin=(0, 0))
                    for shape in _contours(first_expansion, lanes, 2*(1-s.overlap_percent/100),
                                           tolerance=CONTOUR_TOLERANCE/max(rx, ry)))
    for lane, expanded in enumerate(contours):
        checkpoint()
        progress(20 + int(40 * lane / lanes), f'Generating contour {lane + 1} of {lanes}')
        # Recheck clearance after rounding exported coordinates.
        rings = [ring for poly in polygons(expanded) for ring in (poly.exterior, *poly.interiors)]
        for ring in rings:
            checkpoint()
            coords = _rounded_ring_coordinates(ring)
            if len(coords) < 4:
                collapsed_rings.append(LineString(ring.coords))
                continue
            checked, remaining = _step_checked_path(
                coords, machine.xy_step, s.path_tolerance, rx, ry, copper_index, clearance, board)
            coords, line, norm_line, copper_bad, bounds_bad = checked
            short_moves += remaining
            if copper_bad:
                issues.append('A rounded path is too close to protected copper.')
            # Exact bounds for a segment swept with an axis-aligned ellipse.
            if bounds_bad:
                issues.append('An isolation burn footprint exceeds board bounds; increase the board margin or reduce contour count/offset.')
            paths.append(line)
            normalized_paths.append(norm_line)
            if lane == 0:
                first_paths.append(norm_line)
            # Movement fields must remain native Python numbers, not NumPy scalars.
            points = coords.tolist()
            for _ in range(s.passes):
                checkpoint()
                moves.append(Travel(*points[0]))
                moves.extend(path_exposures(points, s.feed, s.power, s.power_x, s.power_y, s.feed_x, s.feed_y))
    if not moves:
        raise ValueError('no isolation paths could be generated')
    # A merged outer outline can hide an inaccessible gap between two pads,
    # or eliminate a small internal hole. Detect uncovered copper boundaries.
    # A round tool cannot reach a sharp concave corner. Allow the ordinary
    # right-angle corner fillet, but detect longer inaccessible recesses.
    # Topology checks separately catch even short gaps and disappearing holes.
    if include_footprint:
        progress(60, 'Checking inaccessible copper and calculating burn area')
        inaccessible, topology_changed, footprint = _finish_geometry(
            first_paths, normalized_paths, normalized, first_expansion, guard, rx, ry, progress)
    else:
        progress(60, 'Checking inaccessible copper')
        inaccessible, topology_changed = _inaccessible_copper(
            first_paths, normalized, first_expansion, guard, rx, ry)
        footprint = None
        progress(70, 'Copper checks complete')
    warnings = ()
    if not inaccessible.is_empty or topology_changed:
        warnings = ('Some copper boundaries cannot be isolated with this spot size (narrow gaps or internal cutouts). Use a smaller measured spot or revise the artwork.',)
    if short_moves:
        warnings += (short_warning(short_moves, machine.xy_step),)
    if compensation_changed_topology:
        warnings += ('Etching compensation joined separate copper areas or closed internal cutouts. '
                     'Reduce compensation if these gaps must remain open.',)
    if collapsed_rings:
        warnings += (f'{len(collapsed_rings)} isolation contour(s) collapsed at export precision '
                     '(0.0001 mm) and were skipped. Review the marked locations.',)
        inaccessible = unary_union([inaccessible, *collapsed_rings])
    job = MotionJob(machine, tuple(moves), s.passes)
    geometry_issues = tuple(dict.fromkeys(issues))
    progress(75, 'Validating isolation paths')
    try:
        if any(v is not None for v in (s.power_x, s.power_y, s.feed_x, s.feed_y)):
            validate_moves(job)
        else:
            _validate_generated_paths(job, paths, s.feed, s.power)
    except ValueError as error:
        issues.append(str(error))
    return Plan(job, protected, board, tuple(paths), footprint,
                inaccessible, tuple(dict.fromkeys(issues)), lanes, geometry_issues, warnings)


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
    plan = with_burn_footprint(plan)
    # Include rejected paths too, so an out-of-board diagnostic is visible.
    x0, y0, x1, y1 = unary_union([plan.board, plan.footprint]).bounds
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {max(150, x1-x0+4)} {y1-y0+24+4*(len(plan.issues)+len(plan.warnings))}">',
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
              'G-code blocked: review issues below.' if plan.issues else
              'G-code available; review isolation warnings below.' if plan.warnings else
              'Geometry checks passed; physical calibration still required.',
              *plan.issues, *('Warning: ' + warning for warning in plan.warnings)]
    for i, label in enumerate(labels):
        lines.append(f'<text x="2" y="{y1-y0+6+4*i}">{escape(label)}</text>')
    return '\n'.join([*lines, '</g></svg>']) + '\n'
