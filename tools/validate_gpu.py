"""Native GPU visual and lifecycle checks; run separately from benchmarks."""
import os
import math
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['QT_QPA_PLATFORM'] = 'windows'
os.environ['TRACECAM_RENDERER'] = 'gpu'

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shapely.geometry import box
from tracecam.ui import BoardView, COLORS, gpu_display, painter_path


def main():
    app = QApplication([])
    view = BoardView()
    view.resize(800, 600)
    view.show()
    QTest.qWaitForWindowExposed(view)
    app.processEvents()
    assert view.gpu_enabled, view.backend_message
    geometry = box(0, 0, 10, 10).difference(box(2, 2, 8, 8)).union(box(4, 4, 6, 6))
    lines = QPainterPath()
    lines.moveTo(3, -3)
    lines.lineTo(7, -3)
    lines.moveTo(3, -7)
    lines.lineTo(7, -7)
    result = gpu_display({'layers': {'Copper': painter_path(geometry), 'Exposure': lines}}, {'Copper': geometry})
    assert 'gpu_error' not in result, result.get('gpu_error')
    view.display(result, {})

    def settle():
        stable = 0
        previous = None
        for _ in range(1000):
            view.viewport().repaint()
            app.processEvents()
            viewport = view.viewport()
            current = viewport.render_stats['overview_builds'] if view.gpu_enabled else None
            stable = stable+1 if current == previous and viewport.pending_overview is None and viewport.pending_backdrop is None else 0
            previous = current
            if stable >= 3:
                break
        else:
            raise AssertionError('Preview tile construction did not converge')
        assert not view.viewport().error, view.viewport().error
        return view.screen().grabWindow(view.winId()).toImage()

    def pixel(image, x, y):
        point = view.viewport().mapTo(view, view.mapFromScene(QPointF(x, -y)))
        dpr = image.devicePixelRatio()
        return image.pixelColor(round(point.x()*dpr), round(point.y()*dpr))

    image = settle()
    for x, y in ((1, 1), (5, 5), (9, 9)):
        assert pixel(image, x, y).name() == COLORS['Copper'], (x, y, pixel(image, x, y).name())
    for x, y in ((3.5, 4.5), (7.5, 5.5)):
        assert pixel(image, x, y).name() != COLORS['Copper'], 'Hole filled'
    # A laser line should be visible inside the hole, with no connector between subpaths.
    color = pixel(image, 5, 3)
    assert color.red() > color.green()+30, color.name()
    assert pixel(image, 3, 5).name() != COLORS['Exposure'], 'Travel bridge drawn'
    original_buffer_ids = {key: value.bufferId() for key, value in view.viewport().buffers.items()}
    point = view.mapFromScene(QPointF(5, -5))
    target = view.mapToScene(point)
    wheel = QWheelEvent(QPointF(point), QPointF(view.viewport().mapToGlobal(point)), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(view.viewport(), wheel)
    settle()
    assert (view.mapFromScene(target)-point).manhattanLength() <= 2
    assert original_buffer_ids == {key: value.bufferId() for key, value in view.viewport().buffers.items()}, 'Zoom reuploaded buffers'
    view.layers['Copper'].setVisible(False)
    image = settle()
    assert pixel(image, 1, 1).name() != COLORS['Copper'], 'Layer toggle failed'
    # Large paths exercise overview rasterization and spatially culled vectors.
    dense = QPainterPath()
    for center_x, center_y in ((5, -5), (15, -8)):
        dense.moveTo(center_x+2, center_y)
        for index in range(1, 40001):
            angle = index*math.tau/40000
            dense.lineTo(center_x+2*math.cos(angle), center_y+2*math.sin(angle))
    data = gpu_display({'layers': {'Exposure': dense}}, {})
    # Persist/reopen the large, spatially partitioned mesh before rendering it.
    from tracecam.project import save_project, load_project
    from tracecam.ui import DEFAULTS
    with tempfile.TemporaryDirectory() as directory:
        project = Path(directory)/'native.tracecam'
        data.update(artifacts={}, issues=[], regions=[], ready=False, summary='Saved dense preview')
        camera = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={'Exposure': True})
        save_project(project, {'machine': DEFAULTS['machine'], 'isolation': DEFAULTS['isolation']},
                     '', b'', data, camera)
        loaded = load_project(project, gpu=True)['result']
        assert loaded['gpu_meshes'] == data['gpu_meshes'], 'Project changed spatial mesh payloads'
        assert loaded['layers'] == data['layers'], 'Project changed preview paths'
        data = loaded
    viewport = view.viewport()
    build_tile = viewport.build_overview_tile
    def checked_build(*args, **kwargs):
        before = viewport.render_stats['segments']
        bitmap = build_tile(*args, **kwargs)
        assert .001 <= viewport.frame_budget.seconds <= .012, 'Adaptive budget outside limits'
        return bitmap
    viewport.build_overview_tile = checked_build
    view.display(data, {})
    image = settle()
    viewport = view.viewport()
    assert not viewport.overview_error, viewport.overview_error
    assert viewport.render_stats['overview_builds'] > 0, 'Overview was not built'
    assert viewport.render_stats['overview_hits'] > 0, 'Overview was not reused'
    assert pixel(image, 5, 3).red() > pixel(image, 5, 3).green()+30, 'Cached line missing'
    assert pixel(image, 5, 5).name() != COLORS['Exposure'], 'Overview filled a hole'
    assert pixel(image, 10, 5).name() != COLORS['Exposure'], 'Overview joined disconnected loops'
    # Stop new raster construction to inspect the immediate zoom fallback.
    original_build = viewport.build_overview_tile
    viewport.build_overview_tile = lambda *args: None
    builds = viewport.render_stats['overview_builds']
    try:
        for factor in (1.25, .64):
            view.scale(factor, factor)
            view.centerOn(5, -3)
            image = settle()
            color = pixel(image, 5, 3)
            assert color.red() > color.green()+30, 'Zoom lost the cached line before sharp tiles were ready'
            assert viewport.render_stats['overview_builds'] == builds
    finally:
        viewport.build_overview_tile = original_build
    settle()
    assert viewport.render_stats['overview_builds'] > builds, 'Zoom never replaced temporary tiles'
    view.fit()
    settle()
    # Evict every detailed image and block rebuilding: whole-board coverage
    # must still survive both on-screen and outside the previously zoomed area.
    protected_bytes = sum(cache.bytes for cache in viewport.backdrops.values())
    assert protected_bytes > 0
    viewport.overviews.clear()
    viewport.build_overview_tile = lambda *args: None
    builds = viewport.render_stats['overview_builds']
    try:
        view.scale(.8, .8)
        image = settle()
        for x, y in ((5, 3), (15, 6)):
            color = pixel(image, x, y)
            assert color.red() > color.green()+30, 'Protected overview disappeared after detail eviction'
        assert viewport.render_stats['overview_builds'] == builds
        assert sum(cache.bytes for cache in viewport.backdrops.values()) == protected_bytes
    finally:
        viewport.build_overview_tile = original_build
    view.fit()
    settle()
    item = view.layers['Exposure']
    item.overview_enabled = False
    image = settle()
    assert pixel(image, 5, 3).red() > pixel(image, 5, 3).green()+30, 'Vector line missing'
    item.overview_enabled = True
    view.scale(4, 4)
    view.centerOn(5, -3)
    builds = viewport.render_stats['overview_builds']
    image = settle()
    assert viewport.render_stats['overview_builds'] > builds, 'Intermediate overview not built'
    assert pixel(image, 5, 3).red() > pixel(image, 5, 3).green()+30
    cached_keys = set(viewport.overviews.entries)
    view.centerOn(5.2, -3)
    image = settle()
    assert cached_keys <= set(viewport.overviews.entries), 'Pan discarded reusable tiles'
    builds = viewport.render_stats['overview_builds']
    view.centerOn(5, -3)
    settle()
    assert viewport.render_stats['overview_builds'] == builds, 'Return pan rebuilt cached tiles'
    view.centerOn(15, -6)
    image = settle()
    assert pixel(image, 15, 6).red() > pixel(image, 15, 6).green()+30, 'Panning exposed a stale cropped overview'
    view.resize(1600, 800)
    image = settle()
    assert pixel(image, 15, 6).red() > pixel(image, 15, 6).green()+30, 'Resize lost the cached layer'
    view.resize(800, 600)
    view.fit()
    view.scale(50, 50)
    view.centerOn(5, -3)
    before = viewport.render_stats['segments']
    hits = viewport.render_stats['overview_hits']
    image = settle()
    assert viewport.render_stats['overview_hits'] == hits, 'Deep zoom used raster overview'
    assert 0 < viewport.render_stats['segments']-before < data['gpu_meshes']['Exposure'].count*2, 'Detailed view failed to cull tiles'
    assert pixel(image, 5, 3).red() > pixel(image, 5, 3).green()+30, 'Zoomed line missing'
    assert viewport.buffers.bytes <= viewport.buffers.budget
    assert viewport.overviews.bytes <= viewport.overviews.budget
    # A hidden layer must not be rendered from a stale overview.
    item.setVisible(False)
    image = settle()
    assert pixel(image, 5, 3).name() != COLORS['Exposure']
    # Exercise the bounded expanded-tile fallback on the same native context.
    viewport.makeCurrent()
    viewport.clear_buffers()
    instanced = viewport.instanced
    viewport.instanced = False
    viewport.buffers.budget = 128*1024
    viewport.doneCurrent()
    item.setVisible(True)
    view.fit()
    image = settle()
    assert pixel(image, 5, 3).red() > pixel(image, 5, 3).green()+30, 'Legacy line fallback failed'
    assert viewport.buffers.bytes <= viewport.buffers.budget
    viewport.makeCurrent()
    viewport.clear_buffers()
    viewport.instanced = instanced
    viewport.buffers.budget = 128*1024*1024
    viewport.doneCurrent()
    # Replacing a job must discard old buffers, and expose the new geometry only.
    replacement = box(20, 20, 22, 22)
    view.display(gpu_display({'layers': {'Copper': painter_path(replacement)}}, {'Copper': replacement}), {})
    image = settle()
    assert len(view.viewport().buffers) == 1
    assert len(view.viewport().overviews) == 0, 'Replacing the job retained old overview images'
    assert not view.viewport().backdrops, 'Replacing the job retained the protected overview'
    assert view.viewport().pending_backdrop is None
    assert pixel(image, 21, 21).name() == COLORS['Copper']
    # Exercise runtime fallback rather than silently accepting a blank preview.
    view.gpu_failed('validation: simulated device failure')
    app.processEvents()
    assert not view.gpu_enabled
    assert 'Copper' in view.layers
    view.close()
    view.deleteLater()
    app.processEvents()
    print('GPU visual, hole, line, layer, cursor zoom, buffer reuse/replacement and CPU fallback checks passed.')


if __name__ == '__main__':
    main()
