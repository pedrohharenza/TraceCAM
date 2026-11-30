"""General Gerber artwork adapter: parsing and ordered image composition.

Curves are polygonized with at most 0.001 mm radial error. This module
produces artwork geometry only, not compensated laser paths or board bounds.
"""

from .cancellation import checkpoint

from dataclasses import dataclass
from hashlib import sha256
from html import escape
import math
from pathlib import Path

from gerbonara import GerberFile
from gerbonara.apertures import CircleAperture
from gerbonara.graphic_objects import Flash, Line, Arc, Region
from gerbonara import graphic_primitives as gp
from gerbonara.utils import MM, approximate_arc
from shapely import make_valid, constrained_delaunay_triangles, get_parts
from shapely.affinity import translate, rotate, scale, affine_transform
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box
from shapely.ops import unary_union

from .gerber_parser import ArtworkParser, BlockAperture

TOLERANCE = 0.001


@dataclass(frozen=True)
class Copper:
    geometry: object
    source_bounds: tuple
    translation: tuple
    object_count: int
    source_hash: str
    file_function: tuple = ()
    file_polarity: str = 'Positive'
    warnings: tuple = ()
    outlines: object = None

    @property
    def preview_geometry(self):
        return self.geometry if self.outlines is None or self.outlines.is_empty else self.geometry.union(self.outlines)


class _ShapeBatch:
    """Union in bounded chunks, then combine chunks with GEOS's spatial union."""
    def __init__(self):
        self.pending = []
        self.chunks = []

    def add(self, shape):
        self.pending.append(shape)
        if len(self.pending) >= 1024:
            self.chunks.append(unary_union(self.pending))
            self.pending.clear()

    def finish(self):
        if self.pending:
            self.chunks.append(unary_union(self.pending))
        if not self.chunks:
            return GeometryCollection()
        return self.chunks[0] if len(self.chunks) == 1 else unary_union(self.chunks)


def _compose_shapes(objects):
    """Merge same-polarity runs without crossing dark/clear boundaries.

    Each input shape already has its aperture-local holes resolved. Dark
    shapes within one run may be unioned together; successive clear shapes
    may likewise be combined into one subtraction. Opposite-polarity runs
    must remain in source order, including zero-width outline operations.
    """
    copper, outlines = GeometryCollection(), GeometryCollection()
    areas, lines = _ShapeBatch(), _ShapeBatch()
    polarity = None

    def apply_run():
        nonlocal copper, outlines
        area, line = areas.finish(), lines.finish()
        if polarity:
            if not area.is_empty:
                copper = area if copper.is_empty else copper.union(area)
            if not line.is_empty:
                outlines = line if outlines.is_empty else outlines.union(line)
        else:
            if not area.is_empty:
                if not copper.is_empty:
                    copper = copper.difference(area)
                if not outlines.is_empty:
                    outlines = outlines.difference(area)
            if not line.is_empty and not outlines.is_empty:
                outlines = outlines.difference(line)

    for shape, dark in objects:
        if polarity is not None and dark != polarity:
            apply_run()
            areas, lines = _ShapeBatch(), _ShapeBatch()
        polarity = dark
        (lines if shape.area == 0 else areas).add(shape)
    if polarity is not None:
        apply_run()
    return copper, outlines


def _segments(radius, tolerance=TOLERANCE):
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError('aperture dimensions must be finite and positive')
    return max(8, math.ceil(math.pi / (4 * math.acos(1 - min(tolerance / radius, 1)))))


def _polygonal(geometry):
    if geometry.geom_type in ('Polygon', 'MultiPolygon'):
        return geometry
    if geometry.geom_type != 'GeometryCollection':
        return GeometryCollection()
    return unary_union([_polygonal(g) for g in geometry.geoms
                        if g.geom_type in ('Polygon', 'MultiPolygon', 'GeometryCollection')])


def _primitive_shape(primitive, tolerance=TOLERANCE):
    if isinstance(primitive, gp.Circle):
        if primitive.r == 0:
            return GeometryCollection()
        return Point(primitive.x, primitive.y).buffer(primitive.r, quad_segs=_segments(primitive.r, tolerance))
    if isinstance(primitive, gp.Line):
        if primitive.width == 0:
            return GeometryCollection()
        return LineString([(primitive.x1, primitive.y1), (primitive.x2, primitive.y2)]).buffer(
            primitive.width/2, quad_segs=_segments(primitive.width/2, tolerance))
    if isinstance(primitive, gp.Rectangle):
        if primitive.w < 0 or primitive.h < 0:
            raise ValueError('Rectangle dimensions must be nonnegative')
        shape = box(primitive.x-primitive.w/2, primitive.y-primitive.h/2,
                    primitive.x+primitive.w/2, primitive.y+primitive.h/2)
        return rotate(shape, primitive.rotation, origin=(primitive.x, primitive.y), use_radians=True)
    polygon = primitive.to_arc_poly().approximate_arcs(max_error=tolerance)
    if len(polygon.outline) < 3:
        return GeometryCollection()
    return _polygonal(make_valid(Polygon(polygon.outline)))


def _aperture_shape(aperture, transform, cache, tolerance):
    shape = GeometryCollection()
    # Holes and clear macro primitives are transparent within the aperture;
    # they must not erase previously drawn image objects.
    if isinstance(aperture, BlockAperture):
        parts = ((_shape(obj, cache, tolerance/transform[2]), obj.polarity_dark) for obj in aperture.objects)
    else:
        parts = ((_primitive_shape(part, tolerance/transform[2]), part.polarity_dark)
                 for part in aperture.flash(0, 0, unit=MM, polarity_dark=True))
    for part, dark in parts:
        shape = shape.union(part) if dark else shape.difference(part)
    (mx, my), angle, factor = transform
    shape = scale(shape, xfact=-factor if mx else factor, yfact=-factor if my else factor, origin=(0, 0))
    return rotate(shape, angle, origin=(0, 0))


def _sweep(shape, coordinates):
    triangles = list(get_parts(constrained_delaunay_triangles(shape)))
    pieces = []
    for a, b in zip(coordinates, coordinates[1:]):
        for triangle in triangles:
            pieces.append(unary_union([translate(triangle, *a), translate(triangle, *b)]).convex_hull)
    return unary_union(pieces)


def _shape(obj, cache, tolerance=TOLERANCE):
    if isinstance(obj, Region):
        return unary_union([_primitive_shape(part, tolerance) for part in obj.to_primitives(unit=MM)])
    if not isinstance(obj, (Flash, Line, Arc)):
        raise ValueError(f'unsupported Gerber object: {type(obj).__name__}')
    ap = obj.aperture
    o = obj.converted(MM)
    transform = getattr(obj, 'tracecam_transform', ((False, False), 0, 1))
    if isinstance(ap, CircleAperture) and ap.hole_dia is None:
        radius = MM(ap.diameter, ap.unit) * transform[2] / 2
        segments = _segments(radius, tolerance/2 if isinstance(o, Arc) else tolerance) if radius else 8
        if isinstance(o, Arc):
            coordinates = list(approximate_arc(o.x1+o.cx, o.y1+o.cy, *o.p1, *o.p2,
                                              o.clockwise, max_error=tolerance/2))
            base = LineString(coordinates)
        else:
            base = Point(o.x, o.y) if isinstance(o, Flash) else LineString([o.p1, o.p2])
        return base.buffer(radius, quad_segs=segments) if radius else base
    aperture_tolerance = tolerance/2 if isinstance(o, Arc) else tolerance
    key = (id(ap), transform, aperture_tolerance)
    if key not in cache:
        cache[key] = _aperture_shape(ap, transform, cache, aperture_tolerance)
    shape = cache[key]
    if isinstance(o, Flash):
        return translate(shape, o.x, o.y)
    coordinates = ([o.p1, o.p2] if isinstance(o, Line) else
                   list(approximate_arc(o.x1+o.cx, o.y1+o.cy, *o.p1, *o.p2,
                                        o.clockwise, max_error=tolerance/2)))
    return _sweep(shape, coordinates)


def load_copper(path, *, origin=None, work_area=None):
    raw = path if isinstance(path, bytes) else Path(path).read_bytes()
    text = raw.decode('utf-8-sig')
    layer = GerberFile()
    parser = ArtworkParser(layer)
    try:
        parser.parse(text)
    except Exception as error:
        raise ValueError(f'Gerber parsing failed: {error}') from error
    cache = {}

    def shapes():
        for obj in layer.objects:
            checkpoint()
            matrix = getattr(obj, 'tracecam_image_transform', (1, 0, 0, 1, 0, 0))
            a, b, d, e = matrix[:4]
            # Account for image-transform amplification of curve error.
            amplification = math.sqrt(max(abs(a)+abs(d), abs(b)+abs(e)) *
                                      max(abs(a)+abs(b), abs(d)+abs(e)))
            if not math.isfinite(amplification) or amplification <= 0:
                raise ValueError('Image transform must have a finite, nonzero scale')
            shape = _shape(obj, cache, TOLERANCE/amplification)
            if matrix != (1, 0, 0, 1, 0, 0):
                shape = affine_transform(shape, matrix)
            if shape.is_empty or not all(math.isfinite(v) for v in shape.bounds):
                raise ValueError('Gerber object has no finite artwork area')
            yield shape, obj.polarity_dark

    copper, outlines = _compose_shapes(shapes())
    if parser.negative_image and not copper.is_empty:
        copper = box(*copper.bounds).difference(copper)
    combined = copper if outlines.is_empty else copper.union(outlines)
    if combined.is_empty or not combined.is_valid or not all(math.isfinite(v) for v in combined.bounds):
        raise ValueError('Gerber has no valid finite artwork area')
    bounds = combined.bounds
    if not outlines.is_empty:
        parser.messages.append('Zero-width artwork is shown as outlines; it has no filled area for isolation.')
    dx = dy = 0
    if origin is not None:
        if len(origin) != 2 or not all(math.isfinite(v) and v >= 0 for v in origin):
            raise ValueError('origin must contain two finite nonnegative millimeter values')
        dx, dy = origin[0] - bounds[0], origin[1] - bounds[1]
        copper = translate(copper, dx, dy)
        outlines = translate(outlines, dx, dy)
    if work_area is not None:
        if len(work_area) != 2 or not all(math.isfinite(v) and v > 0 for v in work_area):
            raise ValueError('work area must contain two finite positive millimeter values')
        area = box(0, 0, *work_area)
        if ((not copper.is_empty and not area.covers(copper)) or
                (not outlines.is_empty and not area.covers(outlines))):
            raise ValueError('copper exceeds work area; set --origin or increase --work-area')
    return Copper(copper, bounds, (dx, dy), len(layer.objects), sha256(raw).hexdigest(),
                  tuple(layer.file_attrs.get('.FileFunction', ())),
                  ','.join(layer.file_attrs.get('.FilePolarity', ('Positive',))),
                  tuple(dict.fromkeys(parser.messages)), outlines)


def preview_svg(copper, name):
    x0, y0, x1, y1 = copper.preview_geometry.bounds
    width, height = x1 - x0, y1 - y0
    paths = []
    polygons = [copper.geometry] if copper.geometry.geom_type == 'Polygon' else copper.geometry.geoms
    for polygon in polygons:
        rings = [polygon.exterior, *polygon.interiors]
        path = ' '.join('M ' + ' L '.join(f'{x:.6f},{y:.6f}' for x, y in ring.coords) + ' Z' for ring in rings)
        paths.append(f'<path d="{path}"/>')
    if copper.outlines is not None and not copper.outlines.is_empty:
        pending = [copper.outlines]
        while pending:
            outline = pending.pop()
            if hasattr(outline, 'geoms'):
                pending.extend(outline.geoms)
            elif outline.geom_type == 'Point':
                paths.append(f'<circle cx="{outline.x}" cy="{outline.y}" r="0.025"/>')
            else:
                path = 'M ' + ' L '.join(f'{x:.6f},{y:.6f}' for x, y in outline.coords)
                paths.append(f'<path d="{path}" fill="none" stroke="#b87333" stroke-width="0.05"/>')
    label = f'Artwork: {width:.3f} x {height:.3f} mm | +X right, +Y up | source orientation'
    coordinates = f'X {x0:.3f} to {x1:.3f}; Y {y0:.3f} to {y1:.3f} mm. Artwork extent.'
    # Label space is independent of artwork dimensions, keeping text readable.
    view_width = max(width + 4, 125)
    return '\n'.join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{view_width}mm" height="{height+18}mm" viewBox="0 0 {view_width} {height+18}">',
        f'<title>{escape(name)} — Gerber artwork preview</title>',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<g id="copper" transform="translate({2-x0} {2+y1}) scale(1 -1)" fill="#b87333" fill-rule="evenodd">',
        *paths, '</g>',
        f'<g font-family="sans-serif" font-size="2"><text x="2" y="{height+6}">{escape(name)}</text>',
        f'<text x="2" y="{height+10}">{label}</text>',
        f'<text x="2" y="{height+14}">{coordinates}</text></g></svg>',
    ]) + '\n'
