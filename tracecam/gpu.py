"""Display-only OpenGL meshes. Geometry preparation never needs a GL context."""
from dataclasses import dataclass
import numpy as np
from PySide6.QtCore import QRectF, Signal
from PySide6.QtGui import QColor, QSurfaceFormat, QVector2D, QVector4D
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QGraphicsItem


@dataclass(frozen=True)
class Mesh:
    vertices: bytes
    count: int
    bounds: tuple
    lines: bool = False
    levels: tuple = ()


def _fill_parts(geometry, vertex_limit=4096, depth=0):
    """Clip complex polygons into disjoint spatial pieces before triangulation."""
    from shapely import get_num_coordinates
    from shapely.geometry import box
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
    if lod and segments:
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
            if len(reduced)*6 < previous_count*.8:
                level = _segment_mesh(reduced)
                levels.append((tolerance, level))
                previous_count = level.count
        mesh = replace(mesh, levels=tuple(levels))
    return mesh


def _segment_mesh(segments):
    if not segments:
        return Mesh(b'', 0, (0, 0, 0, 0), True)
    endpoints = np.repeat(np.asarray(segments), 6, axis=0)
    corners = np.tile([(0, -1), (1, -1), (1, 1), (0, -1), (1, 1), (0, 1)], (len(segments), 1))
    return mesh_from_vertices(np.column_stack((endpoints, corners)), True)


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
    float coverage = clamp(radius + 0.5 - distance, 0.0, 1.0);
    if (dashed && mod(max(local.x,0.0), 6.0) > 4.0) discard;
    gl_FragColor = vec4(color.rgb, color.a * coverage);
}
"""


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
        self.buffers = {}
        self.error = ''
        self.renderer = ''

    def initializeGL(self):
        self.context().aboutToBeDestroyed.connect(self.cleanup)
        try:
            functions = self.context().functions()
            functions.initializeOpenGLFunctions()
            self.renderer = str(functions.glGetString(0x1F01))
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
        for program in self.programs.values():
            program.removeAllShaders()
        self.programs.clear()
        self.doneCurrent()

    def clear_buffers(self):
        for buffer in self.buffers.values():
            buffer.destroy()
        self.buffers.clear()

    def draw_mesh(self, mesh, key, painter, color, width, dashed):
        if not mesh.count or self.error:
            return
        transform = painter.worldTransform()
        logical_width, logical_height = self.width(), self.height()
        painter.beginNativePainting()
        program = None
        buffer = None
        try:
            functions = self.context().functions()
            functions.glDisable(0x0B71)  # depth test
            functions.glDisable(0x0B44)  # cull face
            functions.glDisable(0x0B90)  # stencil test
            functions.glEnable(0x0BE2)   # blend
            functions.glBlendFunc(0x0302, 0x0303)
            program = self.programs[mesh.lines]
            if not program.bind():
                raise RuntimeError('Could not bind preview shader')
            buffer = self.buffers.get(key)
            if buffer is None:
                buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
                if not buffer.create() or not buffer.bind():
                    raise RuntimeError('Could not allocate preview vertex buffer')
                buffer.setUsagePattern(QOpenGLBuffer.StaticDraw)
                buffer.allocate(mesh.vertices, len(mesh.vertices))
                if buffer.size() != len(mesh.vertices):
                    buffer.destroy()
                    raise RuntimeError('Insufficient GPU buffer memory')
                self.buffers[key] = buffer
            buffer.bind()
            program.setUniformValue('scale', QVector2D(2*transform.m11()/logical_width,
                                                       -2*transform.m22()/logical_height))
            program.setUniformValue('offset', QVector2D(2*transform.dx()/logical_width-1,
                                                        1-2*transform.dy()/logical_height))
            rgba = QColor(color)
            program.setUniformValue('color', QVector4D(rgba.redF(), rgba.greenF(), rgba.blueF(), 1))
            if mesh.lines:
                dpr = self.devicePixelRatioF()
                program.setUniformValue('viewport', QVector2D(logical_width*dpr, logical_height*dpr))
                program.setUniformValue(program.uniformLocation('radius'), float(width*dpr/2))
                program.setUniformValue(program.uniformLocation('dashed'), int(dashed))
                attributes = [('start', 0), ('end', 8), ('corner', 16)]
                stride = 24
            else:
                attributes, stride = [('position', 0)], 8
            for attribute, offset in attributes:
                program.enableAttributeArray(attribute)
                program.setAttributeBuffer(attribute, 0x1406, offset, 2, stride)
            functions.glDrawArrays(0x0004, 0, mesh.count)  # triangles
            for attribute, _ in attributes:
                program.disableAttributeArray(attribute)
        except Exception as error:
            self.error = str(error)
            self.failed.emit(self.error)
        finally:
            if buffer is not None:
                buffer.release()
            if program is not None:
                program.release()
            painter.endNativePainting()


class GPUItem(QGraphicsItem):
    def __init__(self, viewport, mesh, color, width=1, dashed=False):
        super().__init__()
        self.viewport, self.mesh, self.color = viewport, mesh, color
        self.width, self.dashed = width, dashed

    def boundingRect(self):
        x0, y0, x1, y1 = self.mesh.bounds
        return QRectF(x0, y0, x1-x0, y1-y0).adjusted(-.001, -.001, .001, .001)

    def paint(self, painter, option, widget=None):
        transform = painter.worldTransform()
        scale = max(abs(transform.m11())+abs(transform.m21()),
                    abs(transform.m12())+abs(transform.m22()))
        mesh, level = select_line_detail(self.mesh, scale*self.viewport.devicePixelRatioF())
        self.viewport.draw_mesh(mesh, (id(self), level), painter, self.color, self.width, self.dashed)
