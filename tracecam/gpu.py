"""Display-only OpenGL meshes. Geometry preparation never needs a GL context."""
from dataclasses import dataclass
from .cancellation import checkpoint
from collections import OrderedDict
import math
import time
import numpy as np
from PySide6.QtCore import QRectF, Signal, Qt, QTimer
from PySide6.QtGui import QColor, QSurfaceFormat, QVector2D, QVector4D, QTransform, QImage, QPainter
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLFramebufferObject
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QGraphicsItem


@dataclass(frozen=True)
class Mesh:
    vertices: bytes
    count: int
    bounds: tuple
    lines: bool = False
    levels: tuple = ()
    tiles: tuple = ()


class ResourceCache:
    """Byte-bounded LRU for context-owned buffers or disposable overview images."""
    def __init__(self, budget, dispose=lambda value: None):
        self.budget, self.dispose = budget, dispose
        self.entries = OrderedDict()
        self.bytes = 0

    def __len__(self):
        return len(self.entries)

    def items(self):
        return ((key, entry[0]) for key, entry in self.entries.items())

    def get(self, key):
        entry = self.entries.pop(key, None)
        if entry is not None:
            self.entries[key] = entry
            return entry[0]

    def put(self, key, value, size):
        if size > self.budget:
            return False
        old = self.entries.pop(key, None)
        if old is not None:
            self.bytes -= old[1]
            self._removed(key)
            self.dispose(old[0])
        while self.bytes + size > self.budget:
            evicted_key, (evicted, count) = self.entries.popitem(last=False)
            self.bytes -= count
            self._removed(evicted_key)
            self.dispose(evicted)
        self.entries[key] = value, size
        self.bytes += size
        self._inserted(key)
        return True

    def _inserted(self, key):
        pass

    def _removed(self, key):
        pass

    def clear(self):
        for key, (value, _) in self.entries.items():
            self._removed(key)
            self.dispose(value)
        self.entries.clear()
        self.bytes = 0


class TileResourceCache(ResourceCache):
    """Image LRU indexed by style, zoom bucket and occupied grid cells."""
    def __init__(self, budget):
        super().__init__(budget)
        self.grids = {}

    def _inserted(self, key):
        base, column, row = key
        style = (base[0], *base[2:])
        self.grids.setdefault(style, {}).setdefault(base[1], set()).add((column, row))

    def _removed(self, key):
        base, column, row = key
        style = (base[0], *base[2:])
        levels = self.grids[style]
        levels[base[1]].remove((column, row))
        if not levels[base[1]]:
            del levels[base[1]]
        if not levels:
            del self.grids[style]

    def overlapping(self, base, rect):
        """Peek at intersecting cells without promoting unused images in the LRU."""
        if rect.isEmpty():
            return
        cells = self.grids.get((base[0], *base[2:]), {}).get(base[1], ())
        size = 256 / 1.25**base[1]
        left, right = math.floor(rect.left()/size), math.ceil(rect.right()/size)
        top, bottom = math.floor(rect.top()/size), math.ceil(rect.bottom()/size)
        # Huge zoom-outs can span millions of empty fine-grid cells. In that
        # case inspect only occupied cells of this matching style and level.
        if (right-left)*(bottom-top) > len(cells):
            coordinates = ((c, r) for c, r in cells if left <= c < right and top <= r < bottom)
        else:
            coordinates = ((c, r) for r in range(top, bottom) for c in range(left, right))
        for column, row in coordinates:
            key = base, column, row
            entry = self.entries.get(key)
            if entry is not None:
                yield key, entry[0], QRectF(column*size, row*size, size, size)


def _fill_parts(geometry, vertex_limit=4096, depth=0):
    """Clip complex polygons into disjoint spatial pieces before triangulation."""
    from shapely import get_num_coordinates
    from shapely.geometry import box
    checkpoint()
    if geometry.is_empty:
        return
    if geometry.geom_type != 'Polygon':
        if hasattr(geometry, 'geoms'):
            for part in geometry.geoms:
                yield from _fill_parts(part, vertex_limit, depth)
        return
    if vertex_limit is None or get_num_coordinates(geometry) <= vertex_limit or depth >= 16:
        yield geometry
        return
    x0, y0, x1, y1 = geometry.bounds
    if x1-x0 >= y1-y0:
        mid = (x0+x1)/2
        if not x0 < mid < x1:
            yield geometry
            return
        cells = (box(x0, y0, mid, y1), box(mid, y0, x1, y1))
    else:
        mid = (y0+y1)/2
        if not y0 < mid < y1:
            yield geometry
            return
        cells = (box(x0, y0, x1, mid), box(x0, mid, x1, y1))
    for cell in cells:
        yield from _fill_parts(geometry.intersection(cell), vertex_limit, depth+1)


def fill_mesh(geometry, *, vertex_limit=4096, simplify_tolerance=0):
    """Constrained triangles preserve polygon boundaries and interior holes."""
    from shapely import constrained_delaunay_triangles, get_coordinates, is_valid, make_valid
    # Buffer unions can contain touching rings. Repair only this display copy;
    # never modify the original manufacturing geometry or its validation.
    if not is_valid(geometry):
        geometry = make_valid(geometry)
    chunks = []
    for part in _fill_parts(geometry, vertex_limit):
        checkpoint()
        if simplify_tolerance:
            # Bound simplification cost by working on the spatial pieces.
            part = part.simplify(simplify_tolerance, preserve_topology=True)
        coordinates = get_coordinates(constrained_delaunay_triangles(part))
        if len(coordinates):
            chunks.append(coordinates.reshape(-1, 4, 2)[:, :3].reshape(-1, 2))
    if not chunks:
        return Mesh(b'', 0, (0, 0, 0, 0))
    vertices = np.concatenate(chunks)
    vertices[:, 1] *= -1
    return mesh_from_vertices(vertices)


def mesh_from_vertices(vertices, lines=False):
    positions = vertices[:, :4].reshape(-1, 2) if lines else vertices
    lower, upper = positions.min(axis=0), positions.max(axis=0)
    return Mesh(np.asarray(vertices, dtype=np.float32).tobytes(), len(vertices),
                (*lower, *upper), lines)


def line_mesh(path, *, lod=False):
    """Independent screen-width capsules; travel moves never join subpaths."""
    segments = []
    paths, current_path = [], []
    previous = None
    for index in range(path.elementCount()):
        if index % 512 == 0:
            checkpoint()
        element = path.elementAt(index)
        current = (element.x, element.y)
        if previous is not None and element.isLineTo() and current != previous:
            segments.append((*previous, *current))
            current_path.append(current)
        elif element.isMoveTo():
            if len(current_path) > 1:
                paths.append(current_path)
            current_path = [current]
        previous = current
    if len(current_path) > 1:
        paths.append(current_path)
    mesh = _segment_mesh(segments)
    if lod and segments and not mesh.tiles:
        from shapely.geometry import LineString
        from shapely import simplify
        from dataclasses import replace
        curves = [LineString(points) for points in paths]
        levels = []
        previous_count = mesh.count
        for tolerance in (.002, .008, .032, .128, .512, 2.048):
            reduced = []
            for curve in simplify(curves, tolerance, preserve_topology=True):
                coords = list(curve.coords)
                reduced.extend((*a, *b) for a, b in zip(coords, coords[1:]) if a != b)
            # Avoid storing nearly identical copies at adjacent zoom levels.
            if len(reduced) < previous_count*.8:
                level = _segment_mesh(reduced)
                levels.append((tolerance, level))
                previous_count = level.count
        mesh = replace(mesh, levels=tuple(levels))
    return mesh


def _segment_mesh(segments):
    if len(segments) == 0:
        return Mesh(b'', 0, (0, 0, 0, 0), True)
    endpoints = np.asarray(segments, dtype=np.float32)
    def leaf(values):
        points = values.reshape(-1, 2)
        return Mesh(values.tobytes(), len(values), (*points.min(axis=0), *points.max(axis=0)), True)
    if len(endpoints) <= 32768:
        return leaf(endpoints)
    # Assign whole segments once; never cut lines at tile boundaries. Bounds
    # include both endpoints, so long lines crossing a tile cannot disappear.
    tiles = []
    def partition(values):
        if len(values) <= 8192:
            tiles.append(leaf(values))
            return
        centers = (values[:, :2] + values[:, 2:]) * .5
        axis = int(np.argmax(np.ptp(centers, axis=0)))
        middle = len(values)//2
        order = np.argpartition(centers[:, axis], middle)
        partition(values[order[:middle]])
        partition(values[order[middle:]])
    partition(endpoints)
    bounds = np.asarray([tile.bounds for tile in tiles])
    return Mesh(b'', len(endpoints), (*bounds[:, :2].min(axis=0), *bounds[:, 2:].max(axis=0)),
                True, tiles=tuple(tiles))


def mesh_bytes(mesh):
    return (len(mesh.vertices) + sum(mesh_bytes(tile) for tile in mesh.tiles)
            + sum(mesh_bytes(level) for _, level in mesh.levels))


def visible_tiles(mesh, rect, margin=0):
    """Conservative culling includes the screen-space stroke and antialias fringe."""
    tiles = mesh.tiles or (mesh,)
    bounds = np.asarray([tile.bounds for tile in tiles])
    keep = ((bounds[:, 0] <= rect.right()+margin) & (bounds[:, 2] >= rect.left()-margin)
            & (bounds[:, 1] <= rect.bottom()+margin) & (bounds[:, 3] >= rect.top()-margin))
    return [(int(index), tiles[index]) for index in np.flatnonzero(keep)]


def overview_cells(rect, raster_scale):
    """Stable 256-physical-pixel cells; pan/resize never changes their identity."""
    if rect.isEmpty():
        return []
    size = 256/raster_scale
    return [(column, row, QRectF(column*size, row*size, size, size))
            for row in range(math.floor(rect.top()/size), math.ceil(rect.bottom()/size))
            for column in range(math.floor(rect.left()/size), math.ceil(rect.right()/size))]


def cached_overview_fragments(cache, base_key, rect, backdrop=None):
    """Cover missing sharp tiles with nearest-scale images, without overlaps."""
    layer, bucket, color, width, dpr = base_key
    levels = []
    for source, protected in ((cache, False), (backdrop, True)):
        if source is None:
            continue
        for candidate in source.grids.get((layer, color, width, dpr), {}):
            if candidate == bucket and not protected:
                continue
            priority = math.inf if protected else abs(candidate-bucket)
            levels.append((priority, -candidate, source))
    levels.sort(key=lambda item: item[:2])
    def candidates():
        for _, negative_bucket, source in levels:
            candidate = -negative_bucket
            base = layer, candidate, color, width, dpr
            # Fetch lazily: once coverage is complete no farther level is searched.
            for key, bitmap, bounds in source.overlapping(base, rect):
                yield key, bitmap, bounds, 1.25**candidate, source
    remaining, fragments = [rect], []
    for cache_key, bitmap, bounds, scale, source in candidates():
        uncovered = []
        used = False
        for area in remaining:
            overlap = area.intersected(bounds)
            if overlap.isEmpty():
                uncovered.append(area)
                continue
            used = True
            fragments.append((bitmap, bounds, scale, overlap))
            # Remove covered rectangles so older zooms cannot double-blend a line.
            for piece in (QRectF(area.left(), area.top(), area.width(), overlap.top()-area.top()),
                          QRectF(area.left(), overlap.bottom(), area.width(), area.bottom()-overlap.bottom()),
                          QRectF(area.left(), overlap.top(), overlap.left()-area.left(), overlap.height()),
                          QRectF(overlap.right(), overlap.top(), area.right()-overlap.right(), overlap.height())):
                if not piece.isEmpty():
                    uncovered.append(piece)
        if used:
            source.get(cache_key)  # keep displayed fallback tiles recently used
        remaining = uncovered
        if not remaining:
            break
    return fragments


def select_line_detail(mesh, pixels_per_unit):
    """Keep simplification error below half a physical screen pixel."""
    selected, index = mesh, 0
    for index_candidate, (tolerance, level) in enumerate(mesh.levels, 1):
        if tolerance * pixels_per_unit <= .5:
            selected, index = level, index_candidate
    return selected, index


FILL_VERTEX = """
#version 120
attribute vec2 position;
uniform vec2 scale;
uniform vec2 offset;
void main() { gl_Position = vec4(position * scale + offset, 0.0, 1.0); }
"""
FILL_FRAGMENT = """
#version 120
uniform vec4 color;
void main() { gl_FragColor = color; }
"""
LINE_VERTEX = """
#version 120
attribute vec2 start;
attribute vec2 end;
attribute vec2 corner;
uniform vec2 scale;
uniform vec2 offset;
uniform vec2 viewport;
uniform float radius;
varying vec2 local;
varying float segmentLength;
void main() {
    vec2 a = (start * scale + offset) * viewport * 0.5;
    vec2 b = (end * scale + offset) * viewport * 0.5;
    vec2 direction = b-a;
    segmentLength = max(length(direction), 0.0001);
    vec2 tangent = direction/segmentLength;
    float fringe = radius + 1.0;
    local = vec2(mix(-fringe, segmentLength+fringe, corner.x), corner.y*fringe);
    vec2 point = a + tangent*local.x + vec2(-tangent.y,tangent.x)*local.y;
    gl_Position = vec4(point * 2.0 / viewport, 0.0, 1.0);
}
"""
LINE_FRAGMENT = """
#version 120
uniform vec4 color;
uniform float radius;
uniform bool dashed;
varying vec2 local;
varying float segmentLength;
void main() {
    float dx = max(max(-local.x, local.x-segmentLength), 0.0);
    float distance = length(vec2(dx, local.y));
    // Keep the requested width fully opaque, even between pixel centers.
    // Fade only the extra one-pixel fringe allocated by LINE_VERTEX.
    float coverage = 1.0 - smoothstep(radius, radius + 1.0, distance);
    if (dashed && mod(max(local.x,0.0), 6.0) > 4.0) discard;
    gl_FragColor = vec4(color.rgb, color.a * coverage);
}
"""


class PreviewFrameBudget:
    """Conservative feedback controller for a 60 Hz preview, in seconds."""
    target = 1/60
    reserve = .002

    def __init__(self):
        self.seconds = .008
        self.fast_frames = 0

    def observe(self, elapsed):
        if elapsed > self.target:
            self.seconds = max(.001, self.seconds-max(.001, elapsed-self.target))
            self.fast_frames = 0
        elif elapsed < self.target-self.reserve:
            self.fast_frames += 1
            if self.fast_frames >= 3:
                self.seconds = min(.012, self.seconds+.0005)
                self.fast_frames = 0
        else:
            self.fast_frames = 0


class GPUViewport(QOpenGLWidget):
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        fmt = QSurfaceFormat()
        fmt.setVersion(2, 1)
        fmt.setSamples(4)
        fmt.setSwapInterval(0)
        fmt.setDepthBufferSize(0)
        fmt.setStencilBufferSize(8)
        self.setFormat(fmt)
        # QGraphicsView owns painting; preserve its framebuffer when Qt
        # composites the viewport or captures it via grabFramebuffer().
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.PartialUpdate)
        self.programs = {}
        self.buffers = ResourceCache(128*1024*1024, lambda buffer: buffer.destroy())
        self.overviews = TileResourceCache(256*1024*1024)
        # One fixed, board-wide low-resolution cache per solid line layer.
        # Kept separately so detailed zooms cannot evict this coverage.
        self.backdrops = {}
        self.pending_backdrop = None
        self.corners = None
        self.instanced = False
        self.overview_error = ''
        self.pending_overview = None
        self.overview_update_pending = False
        self.overview_deadline = None
        self.overview_segments = 0
        self.frame_budget = PreviewFrameBudget()
        self.frame_started = None
        self.tile_work_requested = False
        self.render_stats = dict(segments=0, uploads=0, overview_hits=0, overview_builds=0)
        self.error = ''
        self.renderer = ''

    def initializeGL(self):
        self.context().aboutToBeDestroyed.connect(self.cleanup)
        try:
            functions = self.context().functions()
            functions.initializeOpenGLFunctions()
            self.renderer = str(functions.glGetString(0x1F01))
            version = self.context().format()
            self.instanced = (version.majorVersion(), version.minorVersion()) >= (3, 3)
            if self.instanced:
                self.corners = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
                if not self.corners.create() or not self.corners.bind():
                    raise RuntimeError('Could not allocate shared line corners')
                corners = np.asarray([(0, -1), (1, -1), (1, 1), (0, -1), (1, 1), (0, 1)], dtype=np.float32).tobytes()
                self.corners.allocate(corners, len(corners))
                self.corners.release()
            for lines, vertex, fragment in ((False, FILL_VERTEX, FILL_FRAGMENT),
                                             (True, LINE_VERTEX, LINE_FRAGMENT)):
                program = QOpenGLShaderProgram()
                if not (program.addShaderFromSourceCode(QOpenGLShader.Vertex, vertex)
                        and program.addShaderFromSourceCode(QOpenGLShader.Fragment, fragment)
                        and program.link()):
                    raise RuntimeError(program.log())
                self.programs[lines] = program
        except Exception as error:
            self.error = str(error)
            self.failed.emit(self.error)

    def cleanup(self):
        self.makeCurrent()
        self.clear_buffers()
        if self.corners is not None:
            self.corners.destroy()
            self.corners = None
        for program in self.programs.values():
            program.removeAllShaders()
        self.programs.clear()
        self.doneCurrent()

    def begin_preview_frame(self):
        self.frame_started = time.perf_counter()
        self.overview_deadline = None
        self.overview_segments = 0
        self.tile_work_requested = False

    def end_preview_frame(self):
        if self.tile_work_requested and self.context() is not None and self.isValid():
            # Measure completed GPU work, not just CPU command submission.
            # Only synchronize while tiles are being prepared, never idle pans.
            self.makeCurrent()
            try:
                self.context().functions().glFinish()
            finally:
                self.doneCurrent()
            self.frame_budget.observe(time.perf_counter()-self.frame_started)

    def request_overview_update(self):
        if not self.overview_update_pending:
            self.overview_update_pending = True
            QTimer.singleShot(0, self.finish_overview_update)

    def finish_overview_update(self):
        self.overview_deadline = None
        self.overview_segments = 0
        self.overview_update_pending = False
        self.update()

    def clear_buffers(self):
        self.pending_overview = None
        self.pending_backdrop = None
        self.backdrops.clear()
        self.buffers.clear()
        self.overviews.clear()

    def draw_mesh(self, mesh, key, painter, color, width, dashed):
        self.draw_meshes([(key, mesh)], painter, color, width, dashed)

    def draw_meshes(self, entries, painter, color, width, dashed):
        if self.error:
            return
        transform = painter.worldTransform()
        painter.beginNativePainting()
        try:
            for key, mesh in entries:
                self._draw(mesh, key, transform, self.width(), self.height(),
                           self.devicePixelRatioF(), color, width, dashed)
        except Exception as error:
            self.error = str(error)
            self.failed.emit(self.error)
        finally:
            painter.endNativePainting()

    def _draw(self, mesh, key, transform, logical_width, logical_height, dpr, color, width, dashed):
        if not mesh.count:
            return
        program = None
        buffer = None
        transient = False
        divisors = []
        functions = self.context().extraFunctions()
        try:
            functions.glDisable(0x0B71)  # depth test
            functions.glDisable(0x0B44)  # cull face
            functions.glDisable(0x0B90)  # stencil test
            functions.glEnable(0x0BE2)   # blend
            functions.glBlendFuncSeparate(0x0302, 0x0303, 1, 0x0303)
            program = self.programs[mesh.lines]
            if not program.bind():
                raise RuntimeError('Could not bind preview shader')
            buffer = self.buffers.get(key)
            if buffer is None:
                buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
                if not buffer.create() or not buffer.bind():
                    raise RuntimeError('Could not allocate preview vertex buffer')
                buffer.setUsagePattern(QOpenGLBuffer.StaticDraw)
                payload = mesh.vertices
                if mesh.lines and not self.instanced:
                    # Legacy OpenGL: expand only a bounded visible tile, rather
                    # than retaining six copies of every endpoint on the CPU.
                    endpoints = np.frombuffer(payload, dtype=np.float32).reshape(-1, 4)
                    corners = np.tile([(0, -1), (1, -1), (1, 1), (0, -1), (1, 1), (0, 1)], (len(endpoints), 1))
                    payload = np.column_stack((np.repeat(endpoints, 6, axis=0), corners)).astype(np.float32).tobytes()
                buffer.allocate(payload, len(payload))
                if buffer.size() != len(payload):
                    buffer.destroy()
                    raise RuntimeError('Insufficient GPU buffer memory')
                transient = not self.buffers.put(key, buffer, len(payload))
                self.render_stats['uploads'] += 1
            buffer.bind()
            program.setUniformValue('scale', QVector2D(2*transform.m11()/logical_width,
                                                       -2*transform.m22()/logical_height))
            program.setUniformValue('offset', QVector2D(2*transform.dx()/logical_width-1,
                                                        1-2*transform.dy()/logical_height))
            rgba = QColor(color)
            program.setUniformValue('color', QVector4D(rgba.redF(), rgba.greenF(), rgba.blueF(), 1))
            if mesh.lines:
                program.setUniformValue('viewport', QVector2D(logical_width*dpr, logical_height*dpr))
                # Select the float overload explicitly: PySide can dispatch the
                # generic scalar setter to glUniform1i, leaving a float at zero.
                program.setUniformValue1f(program.uniformLocation('radius'), float(width*dpr/2))
                program.setUniformValue(program.uniformLocation('dashed'), int(dashed))
                attributes = [('start', 0), ('end', 8)] if self.instanced else [('start', 0), ('end', 8), ('corner', 16)]
                stride = 16 if self.instanced else 24
            else:
                attributes, stride = [('position', 0)], 8
            for attribute, offset in attributes:
                program.enableAttributeArray(attribute)
                program.setAttributeBuffer(attribute, 0x1406, offset, 2, stride)
                if mesh.lines and self.instanced:
                    location = program.attributeLocation(attribute)
                    functions.glVertexAttribDivisor(location, 1)
                    divisors.append(location)
            if mesh.lines and self.instanced:
                self.corners.bind()
                program.enableAttributeArray('corner')
                program.setAttributeBuffer('corner', 0x1406, 0, 2, 8)
                functions.glDrawArraysInstanced(0x0004, 0, 6, mesh.count)
                program.disableAttributeArray('corner')
            else:
                functions.glDrawArrays(0x0004, 0, mesh.count*6 if mesh.lines else mesh.count)
            if mesh.lines:
                self.render_stats['segments'] += mesh.count
            for attribute, _ in attributes:
                program.disableAttributeArray(attribute)
        finally:
            for location in divisors:
                functions.glVertexAttribDivisor(location, 0)
            if buffer is not None:
                buffer.release()
                if transient:
                    buffer.destroy()
            if program is not None:
                program.release()

    def overview(self, mesh, key, painter, color, width, scale):
        """World-anchored raster tiles, built incrementally on the GL thread.

        Each update advances tiles within one shared segment/time slice.
        Completed tiles remain usable during panning; detailed zoom uses vectors.
        """
        if self.overview_error:
            return False
        dpr = self.devicePixelRatioF()
        x0, y0, x1, y1 = mesh.bounds
        if max(x1-x0, y1-y0)*scale > 8192:
            self.pending_overview = None
            return False
        inverse, valid = painter.worldTransform().inverted()
        if not valid:
            return False
        bucket = math.ceil(math.log(max(scale, 1e-12), 1.25))
        raster_scale = 1.25**bucket
        margin = (width*dpr/2+2)/raster_scale
        bounds = QRectF(x0-margin, y0-margin, x1-x0+2*margin, y1-y0+2*margin)
        visible = inverse.mapRect(QRectF(0, 0, self.width(), self.height())).intersected(bounds)
        cells = overview_cells(visible, raster_scale)
        # Avoid a redraw/eviction loop on unusually large multi-monitor views.
        if len(cells)*260*260*4 > self.overviews.budget:
            self.pending_overview = None
            return False
        base_key = key, bucket, color, width, dpr
        backdrop_key = key, color, width, dpr
        backdrop = self.backdrops.get(backdrop_key)
        if backdrop is None:
            # Style changes replace the old overview rather than accumulating it.
            for old in list(self.backdrops):
                if old[0] == key:
                    del self.backdrops[old]
            backdrop = TileResourceCache(64*260*260*4)
            self.backdrops[backdrop_key] = backdrop
        overview_bucket = math.floor(math.log(1024/max(x1-x0, y1-y0, 1e-12), 1.25))
        overview_scale = 1.25**overview_bucket
        overview_margin = (width*dpr/2+2)/overview_scale
        overview_bounds = QRectF(x0, y0, x1-x0, y1-y0).adjusted(
            -overview_margin, -overview_margin, overview_margin, overview_margin)
        overview_base = key, overview_bucket, color, width, dpr
        background = [((overview_base, column, row), rect) for column, row, rect in
                      overview_cells(overview_bounds, overview_scale)
                      if backdrop.get((overview_base, column, row)) is None] if mesh.count else []
        missing = []
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        try:
            for column, row, rect in cells:
                cache_key = base_key, column, row
                bitmap = self.overviews.get(cache_key)
                if bitmap is None:
                    missing.append((cache_key, rect))
                else:
                    self.render_stats['overview_hits'] += 1
                    self.draw_overview_tile(painter, bitmap, rect, raster_scale)
            if missing or background:
                self.tile_work_requested = True
                # Finish an in-progress visible tile first, otherwise prioritize
                # the center. Moving away cancels obsolete work without a queue.
                pending_key = self.pending_overview[0] if self.pending_overview else None
                center = visible.center()
                missing.sort(key=lambda cell: (cell[0] != pending_key,
                             (cell[1].center().x()-center.x())**2 +
                             (cell[1].center().y()-center.y())**2))
                if self.overview_deadline is None:
                    now = time.perf_counter()
                    self.overview_deadline = now+self.frame_budget.seconds
                    if self.frame_started is not None:
                        # Keep making progress even if drawing existing layers
                        # already exceeds the frame target on this hardware.
                        self.overview_deadline = max(now+.001, min(self.overview_deadline,
                            self.frame_started+self.frame_budget.target-self.frame_budget.reserve))
                # Establish complete board coverage incrementally, independent
                # of the camera. Pan/zoom never cancels this low-resolution work.
                pending = self.pending_backdrop[0] if self.pending_backdrop else None
                background.sort(key=lambda cell: cell[0] != pending)
                for background_key, rect in background:
                    if time.perf_counter() >= self.overview_deadline:
                        break
                    if self.build_overview_tile(mesh, key, background_key, rect, overview_scale,
                                                overview_margin, painter, color, width*dpr, backdrop) is None:
                        break
                completed = set()
                # Share the budget across tiles AND layers. Completing a cheap
                # tile does not waste the remainder of this update's allowance.
                for cache_key, rect in missing:
                    if time.perf_counter() >= self.overview_deadline:
                        break
                    bitmap = self.build_overview_tile(mesh, key, cache_key, rect,
                                                     raster_scale, margin, painter, color, width*dpr)
                    if bitmap is None:
                        break  # retain this dense tile for the next update
                    self.draw_overview_tile(painter, bitmap, rect, raster_scale)
                    completed.add(cache_key)
                # Only missing cells get a temporary scaled picture. Drawing it
                # after construction avoids showing old pixels underneath a new
                # transparent tile (which would leave thick-line ghosting).
                for cache_key, rect in missing:
                    if cache_key in completed:
                        continue
                    for bitmap, bounds, old_scale, clip in cached_overview_fragments(self.overviews, base_key, rect, backdrop):
                        painter.save()
                        painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
                        self.draw_overview_tile(painter, bitmap, bounds, old_scale)
                        painter.restore()
                self.request_overview_update()
        finally:
            painter.restore()
        return not self.overview_error

    @staticmethod
    def draw_overview_tile(painter, bitmap, rect, raster_scale):
        # Render a two-pixel gutter but clip composition to the exact cell.
        # Filtering can sample across the edge without double-blending seams.
        gutter = 2/raster_scale
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        painter.drawImage(rect.adjusted(-gutter, -gutter, gutter, gutter), bitmap)
        painter.restore()

    def build_overview_tile(self, mesh, key, cache_key, rect, raster_scale,
                            margin, painter, color, width, protected_cache=None):
        pending_name = 'pending_backdrop' if protected_cache is not None else 'pending_overview'
        cache = protected_cache if protected_cache is not None else self.overviews
        painter.beginNativePainting()
        try:
            functions = self.context().extraFunctions()
            pending = getattr(self, pending_name)
            if pending is None or pending[0] != cache_key:
                setattr(self, pending_name, None)
                fbo = QOpenGLFramebufferObject(260, 260)
                if not fbo.isValid() or not fbo.bind():
                    raise RuntimeError('Offscreen tile allocation unavailable')
                functions.glDisable(0x0C11)  # Qt may have left a scissor enabled
                functions.glClearColor(0, 0, 0, 0)
                functions.glClear(0x4000)
                entries = visible_tiles(mesh, rect, margin+2/raster_scale)
                setattr(self, pending_name, [cache_key, fbo, entries, 0])
            pending = getattr(self, pending_name)
            fbo, entries = pending[1:3]
            fbo.bind()
            functions.glDisable(0x0C11)
            functions.glViewport(0, 0, 260, 260)
            transform = QTransform(raster_scale, 0, 0, raster_scale,
                                   2-rect.left()*raster_scale, 2-rect.top()*raster_scale)
            while pending[3] < len(entries):
                index, tile = entries[pending[3]]
                if time.perf_counter() >= self.overview_deadline:
                    break
                self._draw(tile, (key, index), transform, 260, 260, 1, color, width, False)
                pending[3] += 1
                self.overview_segments += tile.count
                # Include actual GPU work in the budget, not just command submission.
                functions.glFinish()
            if pending[3] < len(entries):
                return None
            bitmap = fbo.toImage()
            if bitmap.isNull():
                raise RuntimeError('Offscreen tile readback unavailable')
            if bitmap.format() == QImage.Format.Format_RGBA8888:
                bitmap.reinterpretAsFormat(QImage.Format.Format_RGBA8888_Premultiplied)
            elif bitmap.format() == QImage.Format.Format_ARGB32:
                bitmap.reinterpretAsFormat(QImage.Format.Format_ARGB32_Premultiplied)
            if not cache.put(cache_key, bitmap, bitmap.sizeInBytes()):
                raise RuntimeError('Preview tile exceeds image cache budget')
            setattr(self, pending_name, None)
            self.render_stats['overview_builds'] += 1
            return bitmap
        except Exception as error:
            setattr(self, pending_name, None)
            self.overview_error = str(error)
            return None
        finally:
            functions = self.context().extraFunctions()
            functions.glBindFramebuffer(0x8D40, self.defaultFramebufferObject())
            functions.glViewport(0, 0, round(self.width()*self.devicePixelRatioF()),
                                 round(self.height()*self.devicePixelRatioF()))
            painter.endNativePainting()


class GPUItem(QGraphicsItem):
    def __init__(self, viewport, mesh, color, width=1, dashed=False):
        super().__init__()
        self.viewport, self.mesh, self.color = viewport, mesh, color
        self.width, self.dashed = width, dashed
        self.overview_enabled = True

    def boundingRect(self):
        x0, y0, x1, y1 = self.mesh.bounds
        return QRectF(x0, y0, x1-x0, y1-y0).adjusted(-.001, -.001, .001, .001)

    def paint(self, painter, option, widget=None):
        transform = painter.worldTransform()
        scale = max(abs(transform.m11())+abs(transform.m21()),
                    abs(transform.m12())+abs(transform.m22()))
        mesh, level = select_line_detail(self.mesh, scale*self.viewport.devicePixelRatioF())
        key = id(self), level
        if mesh.tiles:
            if self.overview_enabled and not self.dashed and self.viewport.overview(mesh, key, painter, self.color, self.width,
                                                          scale*self.viewport.devicePixelRatioF()):
                return
            inverse, valid = transform.inverted()
            if not valid:
                return
            visible = inverse.mapRect(QRectF(0, 0, self.viewport.width(), self.viewport.height()))
            entries = [((key, index), tile) for index, tile in
                       visible_tiles(mesh, visible, (self.width/2+2)/max(scale, 1e-12))]
            self.viewport.draw_meshes(entries, painter, self.color, self.width, self.dashed)
        else:
            self.viewport.draw_mesh(mesh, key, painter, self.color, self.width, self.dashed)
