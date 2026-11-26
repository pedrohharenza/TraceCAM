"""Reproducible CPU rendering investigation; does not modify production settings.

Run with the UI environment: python tools/profile_rendering.py
Defaults to Qt's offscreen raster backend. Use --platform windows for a visible
native test window. Results are timings, not a display refresh-rate measurement.
"""
import argparse
import cProfile
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import pstats
import statistics
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def summary(values):
    ordered = sorted(values)
    return dict(samples=len(values), median_ms=statistics.median(values),
                p95_ms=ordered[max(0, math.ceil(.95 * len(values))-1)], max_ms=max(values))


def memory():
    if sys.platform != 'win32':
        return {}
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize',
            'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
            'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
    get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if not get_memory(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        return {'error': 'GetProcessMemoryInfo failed'}
    return {'working_set_mb': counters.WorkingSetSize / 1024**2,
            'peak_working_set_mb': counters.PeakWorkingSetSize / 1024**2}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr')
    parser.add_argument('--config', type=Path, default=ROOT / 'examples/isolation.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'output/render-profile')
    parser.add_argument('--platform', default='offscreen')
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--production', action='store_true', help='measure the current production renderer, without experimental overrides')
    args = parser.parse_args()
    if args.samples < 3:
        parser.error('use at least 3 samples')
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ['QT_QPA_PLATFORM'] = args.platform
    os.environ['TRACECAM_RENDERER'] = 'cpu'  # This harness measures the CPU path.
    from PySide6.QtCore import QPoint, Qt, qVersion
    from PySide6.QtGui import QFont, QFontDatabase, QPainter, QPainterPath
    from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsView
    from PySide6.QtTest import QTest
    from tracecam.cli import parse_isolation_config, isolation_artifacts
    from tracecam.gerber import load_copper
    from tracecam.isolation import generate_isolation
    from tracecam.ui import BoardView, painter_path, motion_paths, footprint_tiles, prepare

    report = {'environment': {'python': sys.version, 'os': platform.platform(), 'qt': qVersion(),
              'backend': args.platform, 'samples': args.samples},
              'config': json.loads(args.config.read_text()), 'stages_ms': {}, 'layers': {},
              'frames': {}, 'interactions': {}, 'experiments': {}, 'memory': {}}
    report['source_sha256'] = hashlib.sha256(args.source.read_bytes()).hexdigest()
    report['renderer'] = 'production' if args.production else 'monolithic experiments'
    app = QApplication([])
    app.setStyle('Fusion')
    if sys.platform == 'win32':
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/segoeui.ttf')
        app.setFont(QFont('Segoe UI', 10))
    report['memory']['startup'] = memory()

    def stage(name, call):
        start = perf_counter()
        value = call()
        report['stages_ms'][name] = (perf_counter()-start)*1000
        print(name, round(report['stages_ms'][name], 2), 'ms', flush=True)
        return value

    machine, settings = parse_isolation_config(report['config'])
    copper = stage('import', lambda: load_copper(args.source, origin=(settings.origin_x, settings.origin_y),
                                               work_area=(machine.width, machine.height)))
    plan = stage('isolation_geometry', lambda: generate_isolation(copper, machine, settings))
    report['job'] = {'movements': len(plan.job.moves), 'loops': len(plan.paths),
                     'issues': plan.issues, 'contours': plan.contour_count}
    report['memory']['after_geometry'] = memory()
    layers = {}
    for name, shape in [('Board', plan.board), ('Copper', plan.copper),
                        ('Burn footprint', plan.footprint), ('Problems', plan.inaccessible)]:
        layers[name] = stage('path_' + name, lambda shape=shape: painter_path(shape))
    layers['Exposure'], layers['Travel'] = stage('motion_paths', lambda: motion_paths(plan.job))
    artifacts = stage('export_serialization', lambda: isolation_artifacts(args.source, copper, plan, settings))
    report['artifact_bytes'] = sum(len(text.encode()) for text in artifacts.values())
    report['memory']['after_paths'] = memory()
    for name, path in layers.items():
        report['layers'][name] = {'path_elements': path.elementCount()}
    display_data = {'layers': layers}
    if args.production:
        display_data['footprint_tiles'] = stage('footprint_tiles', lambda: footprint_tiles(plan.footprint, layers['Burn footprint']))
        report['layers']['Burn footprint']['tiles'] = len(display_data['footprint_tiles'])

    class TimedView(BoardView):
        def __init__(self):
            super().__init__()
            self.paint_times = []
        def paintEvent(self, event):
            start = perf_counter()
            super().paintEvent(event)
            self.paint_times.append((perf_counter()-start)*1000)

    view = TimedView()
    # Synthetic scaling must not depend on the real desktop cursor position.
    view.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
    view.resize(1000, 700)
    view.show()
    app.processEvents()
    stage('scene_setup', lambda: view.display(display_data, {}))
    app.processEvents()
    report['environment']['viewport'] = [view.viewport().width(), view.viewport().height()]
    report['environment']['device_pixel_ratio'] = view.devicePixelRatioF()
    fit_transform = view.transform()
    center = view.scene().itemsBoundingRect().center()

    def visible(names):
        for name, item in view.layers.items():
            item.setVisible(name in names)
        app.processEvents()

    def frame_samples():
        for _ in range(2):
            view.viewport().repaint()
        view.paint_times.clear()
        for _ in range(args.samples):
            view.viewport().repaint()
        return summary(view.paint_times)

    default_layers = set(layers) - {'Travel'}
    for zoom in (1, 8):
        view.setTransform(fit_transform)
        view.scale(zoom, zoom)
        view.expand_pan_area()
        view.centerOn(center)
        for label, names in [('grid_only', set()), *[(name, {name}) for name in layers],
                             ('default', default_layers), ('all', set(layers))]:
            visible(names)
            result = frame_samples()
            report['frames'][f'{zoom}x/{label}'] = result
            print('render', zoom, label, round(result['median_ms'], 2), 'ms', flush=True)

    view.setTransform(fit_transform)
    view.centerOn(center)
    visible(default_layers)

    def zoom_samples():
        values = []
        for i in range(args.samples):
            start = perf_counter()
            factor = 1.02 if i % 2 == 0 else 1/1.02
            view.scale(factor, factor)
            view.centerOn(center)
            view.viewport().repaint()
            values.append((perf_counter()-start)*1000)
        return summary(values)

    report['experiments']['baseline_changing_zoom'] = zoom_samples()
    visible(default_layers - {'Burn footprint'})
    report['experiments']['without_footprint'] = frame_samples()
    report['experiments']['without_footprint_changing_zoom'] = zoom_samples()
    visible(default_layers)

    def interactions(label, interactive=True):
        view.setInteractive(interactive)
        point = view.mapFromScene(center)
        # Move over the board without dragging (Qt scene hit-testing).
        hover = []
        for i in range(args.samples):
            start = perf_counter()
            QTest.mouseMove(view.viewport(), point + QPoint((i % 5) * 3, (i % 3) * 3))
            app.processEvents()
            hover.append((perf_counter()-start)*1000)
        start = perf_counter()
        QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        press_ms = (perf_counter()-start)*1000
        drag = []
        view.paint_times.clear()
        for i in range(args.samples):
            start = perf_counter()
            QTest.mouseMove(view.viewport(), point + QPoint(4 * (i+1), 2 * (i+1)))
            app.processEvents()
            drag.append((perf_counter()-start)*1000)
        QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=point + QPoint(4*args.samples, 2*args.samples))
        report['interactions'][label] = {'press_ms': press_ms, 'hover': summary(hover), 'drag': summary(drag),
                                       'paint': summary(view.paint_times) if view.paint_times else None}
        view.centerOn(center)

    interactions('default', view.isInteractive() if args.production else True)
    if args.production:
        finish(report, args, view, prepare)
        return
    interactions('scene_interaction_disabled', False)
    view.setInteractive(True)
    view.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    report['experiments']['no_antialiasing'] = frame_samples()
    view.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    for name, item in view.layers.items():
        item.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
    report['experiments']['device_cache_warm_static'] = frame_samples()
    interactions('device_cache')
    zoom_times = []
    for i in range(args.samples):
        start = perf_counter()
        view.scale(1.02 if i % 2 == 0 else 1/1.02, 1.02 if i % 2 == 0 else 1/1.02)
        view.centerOn(center)
        view.viewport().repaint()
        zoom_times.append((perf_counter()-start)*1000)
    report['experiments']['device_cache_changing_zoom'] = summary(zoom_times)
    for item in view.layers.values():
        item.setCacheMode(QGraphicsItem.CacheMode.NoCache)
    view.setTransform(fit_transform)
    view.centerOn(center)

    # Preserve exactly the same points, but join consecutive exposure segments
    # into polylines, instead of starting a fresh subpath for every movement.
    from tracecam.core import Expose
    connected = QPainterPath()
    previous = None
    for move in plan.job.moves:
        if isinstance(move, Expose):
            if not isinstance(previous, Expose):
                connected.moveTo(round(previous.x, 4), -round(previous.y, 4))
            connected.lineTo(round(move.x, 4), -round(move.y, 4))
        previous = move
    view.layers['Exposure'].setPath(connected)
    visible({'Exposure'})
    report['experiments']['connected_exposure_only'] = frame_samples()
    visible(default_layers)
    report['experiments']['connected_default'] = frame_samples()
    view.layers['Exposure'].setPath(layers['Exposure'])

    # Clipping the filled footprint into spatial tiles reduces the number of
    # edges processed together by Qt's antialiased polygon rasterizer.
    from shapely.geometry import box
    from PySide6.QtGui import QColor, QPen
    footprint_item = view.layers['Burn footprint']
    footprint_item.setVisible(False)
    x0, y0, x1, y1 = plan.footprint.bounds
    for count in (4, 8):
        tiles = []
        start = perf_counter()
        for row in range(count):
            for column in range(count):
                clip = box(x0 + (x1-x0)*column/count, y0 + (y1-y0)*row/count,
                           x0 + (x1-x0)*(column+1)/count, y0 + (y1-y0)*(row+1)/count)
                tile = plan.footprint.intersection(clip)
                if not tile.is_empty:
                    item = view.scene().addPath(painter_path(tile), QPen(Qt.PenStyle.NoPen))
                    item.setBrush(QColor('#eeb252'))
                    # Same visual stacking as original footprint, below paths.
                    view.scene().removeItem(item)
                    view.scene().addItem(item)
                    item.stackBefore(view.layers['Problems'])
                    tiles.append(item)
        report['experiments'][f'tiles_{count}_setup_ms'] = (perf_counter()-start)*1000
        report['experiments'][f'tiles_{count}_default'] = frame_samples()
        report['experiments'][f'tiles_{count}_changing_zoom'] = zoom_samples()
        view.setTransform(fit_transform)
        view.scale(8, 8)
        view.centerOn(center)
        report['experiments'][f'tiles_{count}_closeup'] = frame_samples()
        view.setTransform(fit_transform)
        view.centerOn(center)
        for item in tiles:
            view.scene().removeItem(item)
    footprint_item.setVisible(True)
    finish(report, args, view, prepare)


def finish(report, args, view, prepare):
    report['memory']['after_benchmark'] = memory()
    view.close()

    profiler = cProfile.Profile()
    profiler.runcall(prepare, args.source, report['config'], 'isolation')
    profiler.dump_stats(str(args.output / 'prepare.prof'))
    with (args.output / 'prepare-profile.txt').open('w') as stream:
        pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(45)
    (args.output / 'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Results:', args.output, flush=True)


if __name__ == '__main__':
    main()
