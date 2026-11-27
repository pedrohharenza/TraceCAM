"""Native CPU/GPU comparison with GPU completion included in timings."""
import json
import os
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from profile_rendering import summary


def main():
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from shapely.affinity import scale, translate
    from shapely.geometry import Point
    from shapely.ops import unary_union
    from tracecam.cli import build_isolation
    from tracecam.ui import BoardView, gpu_display, painter_path, motion_paths, footprint_tiles
    output = ROOT / 'output/gpu-profile'
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setStyle('Fusion')
    config = json.loads((ROOT / 'examples/isolation.json').read_text())
    _, plan, _ = build_isolation(ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr', config)
    exposure, travel = motion_paths(plan.job)
    others = {'Board': painter_path(plan.board), 'Copper': painter_path(plan.copper),
              'Exposure': exposure, 'Travel': travel, 'Problems': painter_path(plan.inaccessible)}
    dense = scale(plan.footprint, xfact=.25, yfact=.25, origin=(0, 0))
    clustered = unary_union([translate(dense, xoff=7*c, yoff=10*r)
                             for r in range(3) for c in range(3)] + [Point(90, 90).buffer(1)])
    report = {'config': config, 'cases': {}}
    for case, geometry, other_layers in [('reference', plan.footprint, others), ('dense', clustered, {})]:
        if '--reference-only' in sys.argv and case != 'reference':
            continue
        path = painter_path(geometry)
        report['cases'][case] = {}
        for backend in (('gpu',) if '--gpu-only' in sys.argv else ('cpu', 'gpu')):
            os.environ['TRACECAM_RENDERER'] = backend
            data = {'layers': dict(other_layers, **{'Burn footprint': path})}
            start = perf_counter()
            if backend == 'gpu':
                gpu_display(data, dict({'Copper': plan.copper} if case == 'reference' else {},
                                       **{'Burn footprint': geometry}))
                if 'gpu_error' in data:
                    raise RuntimeError(data['gpu_error'])
            else:
                data['footprint_tiles'] = footprint_tiles(geometry, path)
            result = {'prepare_ms': (perf_counter()-start)*1000}
            report['cases'][case][backend] = result
            print(case, backend, 'prepared', round(result['prepare_ms'], 2), flush=True)
            class TimedView(BoardView):
                paint_count = 0
                paint_times = None
                def paintEvent(self, event):
                    start = perf_counter()
                    self.paint_count += 1
                    super().paintEvent(event)
                    if self.gpu_enabled:
                        self.viewport().makeCurrent()
                        self.viewport().context().functions().glFinish()
                        self.viewport().doneCurrent()
                    if self.paint_times is not None:
                        self.paint_times.append((perf_counter()-start)*1000)
            view = TimedView()
            view.resize(1000, 700)
            view.show()
            QTest.qWaitForWindowExposed(view)
            app.processEvents()
            if backend == 'gpu' and (not view.gpu_enabled or view.viewport().error):
                raise RuntimeError(view.backend_message + ' ' + getattr(view.viewport(), 'error', ''))
            view.display(data, {'Travel': False})
            x0, y0, x1, y1 = geometry.bounds
            view.fitInView(QRectF(x0-1, -y1-1, x1-x0+2, y1-y0+2), Qt.KeepAspectRatio)
            view.expand_pan_area()
            view.centerOn((x0+x1)/2, -(y0+y1)/2)
            initial = view.transform()
            center = view.mapToScene(view.viewport().rect().center())
            app.processEvents()
            if backend == 'gpu':
                from tracecam.gpu import mesh_bytes
                result.update(renderer=view.viewport().renderer,
                              gpu_bytes=sum(mesh_bytes(mesh) for mesh in data['gpu_meshes'].values()),
                              samples=view.viewport().format().samples())

            def redraw():
                previous = view.paint_count
                view.viewport().repaint()
                app.processEvents()
                if view.paint_count == previous:
                    raise RuntimeError('No viewport paint occurred during measurement')
                if backend == 'gpu':
                    if view.viewport().error:
                        raise RuntimeError(view.viewport().error)
                    view.viewport().makeCurrent()
                    view.viewport().context().functions().glFinish()
                    view.viewport().doneCurrent()

            for operation in ('static', 'pan', 'fine_zoom', 'wheel'):
                view.setTransform(initial)
                view.centerOn(center)
                for _ in range(30):
                    redraw()
                pos = view.mapFromScene(QPointF(10, -15) if case == 'dense' else center)
                times = []
                view.paint_times = []
                for index in range(20):
                    start = perf_counter()
                    if operation == 'pan':
                        bar = view.horizontalScrollBar()
                        bar.setValue(bar.value()+3)
                    elif operation == 'fine_zoom':
                        view.scale(1.02, 1.02)
                    elif operation == 'wheel':
                        event = QWheelEvent(QPointF(pos), QPointF(view.viewport().mapToGlobal(pos)),
                                            QPoint(), QPoint(0, 120 if index < 10 else -120),
                                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
                        app.sendEvent(view.viewport(), event)
                    redraw()
                    times.append((perf_counter()-start)*1000)
                result[operation] = summary(times)
                result[operation]['completed_paint'] = summary(view.paint_times)
                print(case, backend, operation, round(result[operation]['median_ms'], 2), flush=True)
            view.setTransform(initial)
            view.centerOn(center)
            redraw()
            view.screen().grabWindow(view.winId()).save(str(output / f'{case}-{backend}-screen.png'))
            if backend == 'gpu':
                if view.viewport().error:
                    raise RuntimeError(view.viewport().error)
                view.viewport().cleanup()
            view.close()
            view.deleteLater()
            app.processEvents()
    (output / 'results.json').write_text(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
