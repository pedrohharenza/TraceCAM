"""Strict top-copper adapter: Gerbonara parsing, Shapely copper composition.

Curves are polygonized with at most 0.001 mm radial error. This module
produces artwork geometry only, not compensated laser paths or board bounds.
"""

from dataclasses import dataclass
from hashlib import sha256
from html import escape
import math
from pathlib import Path
import re
import warnings

from gerbonara import GerberFile
from gerbonara.apertures import CircleAperture, RectangleAperture
from gerbonara.graphic_objects import Flash, Line, Region
from gerbonara.utils import MM
from shapely import make_valid
from shapely.affinity import translate
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box
from shapely.ops import unary_union

TOLERANCE = 0.001


@dataclass(frozen=True)
class Copper:
    geometry: object
    source_bounds: tuple
    translation: tuple
    object_count: int
    source_hash: str


def _preflight(text):
    # Deliberately gate syntax before parsing: parser recovery must not silently
    # drop unsupported artwork. Attributes carry metadata, not drawing commands.
    commands = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        if text[pos] == '%':
            end = text.find('%', pos + 1)
            if end < 0:
                raise ValueError('unterminated Gerber extended command')
            token = text[pos + 1:end].strip()
            allowed = r'(?:FSLAX\d{2}Y\d{2}|MO(?:MM|IN)|LP[DC]|ADD\d+[CR],[0-9.]+(?:X[0-9.]+)?|T[FADO][^*%]*)\*'
            if not re.fullmatch(allowed, token):
                raise ValueError(f'unsupported Gerber command: %{token[:100]}%')
            commands.append(token)
            pos = end + 1
        else:
            end = text.find('*', pos)
            if end < 0:
                raise ValueError('unterminated Gerber command')
            token = text[pos:end].strip()
            if not (token.startswith('G04') or re.fullmatch(
                    r'(?:G0?1|G36|G37|G75|M02|D\d+|(?:G0?1)?(?:X[+-]?\d+)?(?:Y[+-]?\d+)?D0?[123])', token)):
                raise ValueError(f'unsupported Gerber command: {token[:100]}')
            commands.append(token + '*')
            pos = end + 1
    if not commands or commands[-1] != 'M02*' or commands.count('M02*') != 1:
        raise ValueError('Gerber must end with exactly one M02 command')
    if sum(c.startswith('FS') for c in commands) != 1 or sum(c.startswith('MO') for c in commands) != 1:
        raise ValueError('Gerber requires one explicit absolute coordinate format and unit command')
    depth = 0
    for command in commands:
        if command == 'G36*':
            if depth:
                raise ValueError('nested Gerber regions are unsupported')
            depth = 1
        elif command == 'G37*':
            if not depth:
                raise ValueError('unmatched region end')
            depth = 0
    if depth:
        raise ValueError('unterminated Gerber region')


def _segments(radius):
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError('aperture dimensions must be finite and positive')
    return max(8, math.ceil(math.pi / (4 * math.acos(1 - min(TOLERANCE / radius, 1)))))


def _polygonal(geometry):
    if geometry.geom_type in ('Polygon', 'MultiPolygon'):
        return geometry
    if geometry.geom_type != 'GeometryCollection':
        return GeometryCollection()
    return unary_union([_polygonal(g) for g in geometry.geoms
                        if g.geom_type in ('Polygon', 'MultiPolygon', 'GeometryCollection')])


def _shape(obj):
    if isinstance(obj, Region):
        region = next(obj.to_primitives(unit=MM))
        if any(region.arc_centers):
            raise ValueError('arc regions are unsupported')
        if len(region.outline) < 4 or region.outline[0] != region.outline[-1]:
            raise ValueError('region must have a closed polygon outline')
        # Gerber cut-ins can retrace edges. make_valid's linework method applies
        # even/odd filling and preserves these holes; discard only zero-area edges.
        return _polygonal(make_valid(Polygon(region.outline)))
    if not isinstance(obj, (Flash, Line)):
        raise ValueError(f'unsupported Gerber object: {type(obj).__name__}')
    ap = obj.aperture
    if type(ap) not in (CircleAperture, RectangleAperture) or ap.hole_dia is not None:
        raise ValueError('only solid circular and rectangular apertures are supported')
    o = obj.converted(MM)
    if isinstance(ap, CircleAperture):
        radius = MM(ap.diameter, ap.unit) / 2
        segments = _segments(radius)
        base = Point(o.x, o.y) if isinstance(o, Flash) else LineString([o.p1, o.p2])
        return base.buffer(radius, quad_segs=segments)
    if not isinstance(o, Flash):
        raise ValueError('tracks require a circular aperture')
    w, h = MM(ap.w, ap.unit), MM(ap.h, ap.unit)
    _segments(w / 2)
    _segments(h / 2)
    return box(o.x - w / 2, o.y - h / 2, o.x + w / 2, o.y + h / 2)


def load_copper(path, *, origin=None, work_area=None):
    raw = Path(path).read_bytes()
    text = raw.decode('utf-8-sig')
    _preflight(text)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            layer = GerberFile.from_string(text)
    except Exception as error:
        raise ValueError(f'Gerber parsing failed: {error}') from error
    if layer.file_attrs.get('.FileFunction', ())[:3] != ('Copper', 'L1', 'Top'):
        raise ValueError('expected explicit X2 FileFunction Copper,L1,Top')
    if layer.file_attrs.get('.FilePolarity', ('Positive',)) != ('Positive',):
        raise ValueError('negative file polarity is unsupported')
    copper = GeometryCollection()
    for obj in layer.objects:
        shape = _shape(obj)
        if shape.is_empty or not all(math.isfinite(v) for v in shape.bounds):
            raise ValueError('Gerber object has no finite copper area')
        copper = copper.union(shape) if obj.polarity_dark else copper.difference(shape)
    if copper.is_empty or not copper.is_valid or not all(math.isfinite(v) for v in copper.bounds):
        raise ValueError('Gerber has no valid finite copper area')
    bounds = copper.bounds
    dx = dy = 0
    if origin is not None:
        if len(origin) != 2 or not all(math.isfinite(v) and v >= 0 for v in origin):
            raise ValueError('origin must contain two finite nonnegative millimeter values')
        dx, dy = origin[0] - bounds[0], origin[1] - bounds[1]
        copper = translate(copper, dx, dy)
    if work_area is not None:
        if len(work_area) != 2 or not all(math.isfinite(v) and v > 0 for v in work_area):
            raise ValueError('work area must contain two finite positive millimeter values')
        if not box(0, 0, *work_area).covers(copper):
            raise ValueError('copper exceeds work area; set --origin or increase --work-area')
    return Copper(copper, bounds, (dx, dy), len(layer.objects), sha256(raw).hexdigest())


def preview_svg(copper, name):
    x0, y0, x1, y1 = copper.geometry.bounds
    width, height = x1 - x0, y1 - y0
    paths = []
    polygons = [copper.geometry] if copper.geometry.geom_type == 'Polygon' else copper.geometry.geoms
    for polygon in polygons:
        rings = [polygon.exterior, *polygon.interiors]
        path = ' '.join('M ' + ' L '.join(f'{x:.6f},{y:.6f}' for x, y in ring.coords) + ' Z' for ring in rings)
        paths.append(f'<path d="{path}"/>')
    label = f'Copper: {width:.3f} x {height:.3f} mm | +X right, +Y up | no mirroring'
    coordinates = f'X {x0:.3f} to {x1:.3f}; Y {y0:.3f} to {y1:.3f} mm. Copper extent, not board outline.'
    # Label space is independent of artwork dimensions, keeping text readable.
    view_width = max(width + 4, 125)
    return '\n'.join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{view_width}mm" height="{height+18}mm" viewBox="0 0 {view_width} {height+18}">',
        f'<title>{escape(name)} — top copper preview</title>',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<g id="copper" transform="translate({2-x0} {2+y1}) scale(1 -1)" fill="#b87333" fill-rule="evenodd">',
        *paths, '</g>',
        f'<g font-family="sans-serif" font-size="2"><text x="2" y="{height+6}">{escape(name)}</text>',
        f'<text x="2" y="{height+10}">{label}</text>',
        f'<text x="2" y="{height+14}">{coordinates}</text></g></svg>',
    ]) + '\n'
