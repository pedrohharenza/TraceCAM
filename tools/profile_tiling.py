"""Same-process A/B comparison of frozen uniform and adaptive vector tiling."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from profile_rendering import summary, memory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', default='offscreen')
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--cache', action='store_true', help='compare adaptive vectors with image caching')
    parser.add_argument('--output', type=Path, default=ROOT / 'output/adaptive-tiling')
    args = parser.parse_args()
    if args.samples < 3:
        parser.error('at least three samples required')
    os.environ['QT_QPA_PLATFORM'] = args.platform
    os.environ['TRACECAM_RENDERER'] = 'cpu'
    from PySide6.QtCore import QRectF, Qt, qVersion
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication, QGraphicsView
    from shapely.affinity import scale, translate
    from shapely.geometry import Point
    from shapely.ops import unary_union
    from tracecam.cli import build_isolation
    from tracecam.ui import BoardView, painter_path, motion_paths, footprint_tiles, TileImageCache
    from uniform_tile_reference import uniform_footprint_tiles
    app = QApplication([])
    app.setStyle('Fusion')
    if sys.platform == 'win32':
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/segoeui.ttf')
        app.setFont(QFont('Segoe UI', 10))
    config = json.loads((ROOT / 'examples/isolation.json').read_text())
    source = ROOT / 'examples/gerber/PCB_Project-Top Layer.gbr'
    copper, plan, settings = build_isolation(source, config)
    exposure, travel = motion_paths(plan.job)
    original_layers = {'Board': painter_path(plan.board), 'Copper': painter_path(plan.copper),
                       'Exposure': exposure, 'Travel': travel, 'Problems': painter_path(plan.inaccessible)}
    # A rendering-only stress fixture: nine dense copies near one corner,
    # plus a distant simple pad. It does not claim to be a manufacturable job.
    dense = scale(plan.footprint, xfact=.25, yfact=.25, origin=(0, 0))
    clustered = unary_union([translate(dense, xoff=7*col, yoff=10*row)
                             for row in range(3) for col in range(3)] + [Point(90, 90).buffer(1)])
    report = {'qt': qVersion(), 'backend': args.platform, 'config': config,
              'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(), 'cases': {}}

    class View(BoardView):
        def __init__(self):
            super().__init__()
            self.times = []
        def paintEvent(self, event):
            start = perf_counter()
            super().paintEvent(event)
            self.times.append((perf_counter()-start)*1000)

    view = View()
    view.resize(1000, 700)
    view.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
    view.show()
    app.processEvents()
    report['viewport'] = [view.viewport().width(), view.viewport().height()]
    report['device_pixel_ratio'] = view.devicePixelRatioF()

    for case, geometry, other_layers in [('reference', plan.footprint, original_layers),
                                        ('clustered-nine-copies', clustered, {})]:
        path = painter_path(geometry)
        results = {'elements': path.elementCount(), 'bounds': geometry.bounds}
        report['cases'][case] = results
        x0, y0, x1, y1 = geometry.bounds
        variants = ([('vectors', footprint_tiles), ('cached', footprint_tiles)] if args.cache else
                    [('uniform', uniform_footprint_tiles), ('adaptive', footprint_tiles)])
        for name, builder in variants:
            TileImageCache.DEFAULT_BYTES = 64*1024*1024 if name == 'cached' else 0
            start = perf_counter()
            tiles = builder(geometry, path)
            data = {'prepare_ms': (perf_counter()-start)*1000, 'tiles': len(tiles),
                    'overview_tiles': len(getattr(tiles, 'overview_tiles', ())),
                    'tile_elements': sum(p.elementCount() for _, p in tiles),
                    'max_tile_elements': max(p.elementCount() for _, p in tiles),
                    'tile_widths_mm': sorted(set(round(core.width(), 4) for core, _ in tiles)), 'frames': {}}
            results[name] = data
            layers = dict(other_layers, **{'Burn footprint': path})
            view.display({'layers': layers, 'footprint_tiles': tiles}, {'Travel': False})
            app.processEvents()
            for zoom in (1, 8):
                # Fixed camera for both implementations, independent of item bounds.
                view.fitInView(QRectF(x0-1, -y1-1, x1-x0+2, y1-y0+2), Qt.KeepAspectRatio)
                view.scale(zoom, zoom)
                view.expand_pan_area()
                if case == 'clustered-nine-copies' and zoom == 8:
                    view.centerOn(10, -15)
                else:
                    view.centerOn((x0+x1)/2, -(y0+y1)/2)
                app.processEvents()
                for _ in range(2):
                    view.viewport().repaint()
                view.times.clear()
                for _ in range(args.samples):
                    view.viewport().repaint()
                data['frames'][str(zoom)] = summary(view.times)
                layer = view.layers['Burn footprint']
                pixels = abs(view.transform().m11()) * view.devicePixelRatioF()
                data['frames'][str(zoom)]['tile_mode'] = ('adaptive' if layer.minimum_tile_size*pixels >= 24
                                                        else 'overview' if layer.overview_size*pixels >= 24 else 'original')
                for operation in ('pan', 'pan_warm', 'zoom'):
                    view.times.clear()
                    for step in range(args.samples):
                        if operation.startswith('pan'):
                            view.horizontalScrollBar().setValue(view.horizontalScrollBar().value()+3)
                        else:
                            view.scale(1.02, 1.02)
                        view.viewport().repaint()
                    data['frames'][f'{zoom}_{operation}'] = summary(view.times)
                layer = view.layers['Burn footprint']
                data['cache'] = {'bytes': layer.image_cache.bytes, 'hits': layer.image_cache.hits,
                                 'misses': layer.image_cache.misses}
                print(case, name, zoom, 'tiles', len(tiles), 'ms', round(data['frames'][str(zoom)]['median_ms'], 2), flush=True)
            data['memory'] = memory()
    view.close()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'results.json').write_text(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
