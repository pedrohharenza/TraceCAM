"""Layer ablation, real wheel events and CPU profiles of the current renderer."""
import cProfile
import hashlib
import json
import os
from pathlib import Path
import pstats
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from profile_rendering import summary


def main():
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    os.environ['TRACECAM_RENDERER'] = 'cpu'
    from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, qVersion
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication
    from shapely.affinity import scale, translate
    from shapely.geometry import Point
    from shapely.ops import unary_union
    from tracecam.cli import build_isolation
    from tracecam.ui import BoardView, painter_path, motion_paths, footprint_tiles, TileImageCache

    output = ROOT / 'output/current-render-detail'
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setStyle('Fusion')
    source = ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr'
    config = json.loads((ROOT / 'examples/isolation.json').read_text())
    _, plan, _ = build_isolation(source, config)
    exposure, travel = motion_paths(plan.job)
    other = {'Board': painter_path(plan.board), 'Copper': painter_path(plan.copper),
             'Exposure': exposure, 'Travel': travel, 'Problems': painter_path(plan.inaccessible)}
    dense = scale(plan.footprint, xfact=.25, yfact=.25, origin=(0, 0))
    clustered = unary_union([translate(dense, xoff=7*c, yoff=10*r)
                             for r in range(3) for c in range(3)] + [Point(90, 90).buffer(1)])
    view = BoardView()
    view.resize(1000, 700)
    view.show()
    app.processEvents()
    report = {'qt': qVersion(), 'dpr': view.devicePixelRatioF(),
              'viewport': [view.viewport().width(), view.viewport().height()],
              'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(), 'config': config,
              'cases': {}}
    for name, geometry, others in [('reference', plan.footprint, other), ('dense', clustered, {})]:
        path = painter_path(geometry)
        start = perf_counter()
        tiles = footprint_tiles(geometry, path)
        results = {'tile_preparation_ms': (perf_counter()-start)*1000, 'measurements': {}}
        report['cases'][name] = results
        view.display({'layers': dict(others, **{'Burn footprint': path}), 'footprint_tiles': tiles}, {'Travel': False})
        x0, y0, x1, y1 = geometry.bounds
        view.fitInView(QRectF(x0-1, -y1-1, x1-x0+2, y1-y0+2), Qt.KeepAspectRatio)
        view.expand_pan_area()
        view.centerOn((x0+x1)/2, -(y0+y1)/2)
        app.processEvents()
        initial = view.transform()
        center = view.mapToScene(view.viewport().rect().center())
        layer = view.layers['Burn footprint']

        def reset():
            layer.image_cache = TileImageCache()
            view.setTransform(initial)
            view.centerOn(center)
            app.processEvents()
            for _ in range(3):
                view.viewport().repaint()

        def run(operation):
            values = []
            wheel_position = view.mapFromScene(QPointF(10, -15) if name == 'dense' else center)
            for index in range(20):
                start = perf_counter()
                if operation == 'fine_zoom':
                    view.scale(1.02, 1.02)
                elif operation == 'wheel':
                    pos = wheel_position
                    event = QWheelEvent(QPointF(pos), QPointF(view.viewport().mapToGlobal(pos)),
                                        QPoint(), QPoint(0, 120 if index < 10 else -120),
                                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
                    app.sendEvent(view.viewport(), event)
                elif operation == 'pan':
                    bar = view.horizontalScrollBar()
                    bar.setValue(bar.value()+3)
                view.viewport().repaint()
                values.append((perf_counter()-start)*1000)
            return summary(values)

        variants = [('default', None), ('no_footprint', 'Burn footprint')]
        if name == 'reference':
            variants += [('no_exposure', 'Exposure'), ('no_copper', 'Copper')]
        for label, hidden in variants:
            for layer_name, item in view.layers.items():
                item.setVisible(layer_name not in ('Travel', hidden))
            for operation in ('static', 'pan', 'fine_zoom', 'wheel'):
                reset()
                cache = layer.image_cache
                hits, misses = cache.hits, cache.misses
                result = run(operation)
                result.update(cache_hits=cache.hits-hits, cache_misses=cache.misses-misses,
                              cache_bytes=cache.bytes)
                results['measurements'][f'{label}/{operation}'] = result
                print(name, label, operation, round(result['median_ms'], 2), flush=True)
        for layer_name, item in view.layers.items():
            item.setVisible(layer_name != 'Travel')
        for operation in ('static', 'fine_zoom'):
            reset()
            profiler = cProfile.Profile()
            profiler.runcall(run, operation)
            with (output / f'{name}-{operation}.txt').open('w') as stream:
                pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(40)
    view.close()
    (output / 'results.json').write_text(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
