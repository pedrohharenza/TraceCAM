"""Measure cache-boundary panning using saved 500-contour benchmark paths."""
import os
import argparse
from pathlib import Path
import sys
import json
from time import perf_counter
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(QT_QPA_PLATFORM='windows', TRACECAM_RENDERER='gpu')
from PySide6.QtCore import QFile, QIODevice, QDataStream
from PySide6.QtGui import QPainterPath
from PySide6.QtWidgets import QApplication
from tracecam.ui import BoardView, gpu_display
from profile_rendering import summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'docs/performance/preview-tile-panning-500.json')
    args = parser.parse_args()
    folder = ROOT/'output/preview-optimizations-500'
    file = QFile(str(folder/'paths.bin'))
    assert file.open(QIODevice.OpenModeFlag.ReadOnly), 'Run profile_preview_optimizations.py first'
    stream = QDataStream(file)
    layers = {}
    for name in ('Board', 'Copper', 'Problems', 'Exposure', 'Travel'):
        path = QPainterPath()
        stream >> path
        if name in ('Board', 'Exposure'):
            layers[name] = path
    file.close()
    app = QApplication([])
    data = gpu_display({'layers': layers}, {})
    class TimedView(BoardView):
        samples = None
        def paintEvent(self, event):
            start = perf_counter()
            super().paintEvent(event)
            if self.gpu_enabled:
                self.viewport().makeCurrent()
                self.viewport().context().functions().glFinish()
                self.viewport().doneCurrent()
            if self.samples is not None:
                self.samples.append((perf_counter()-start)*1000)
    view = TimedView()
    view.setWindowTitle('TraceCAM tile panning validation')
    view.resize(1356, 969)
    view.show()
    app.processEvents()
    view.display(data, {})
    view.scale(1.25**6, 1.25**6)
    viewport = view.viewport()
    assert view.gpu_enabled
    def frame():
        start = perf_counter()
        viewport.repaint()
        viewport.makeCurrent()
        viewport.context().functions().glFinish()
        viewport.doneCurrent()
        elapsed = (perf_counter()-start)*1000
        app.processEvents()
        assert not viewport.error and not viewport.overview_error
        return elapsed
    def settle():
        stable, previous = 0, -1
        for _ in range(2000):
            frame()
            builds = viewport.render_stats['overview_builds']
            stable = stable+1 if builds == previous and viewport.pending_overview is None and viewport.pending_backdrop is None else 0
            previous = builds
            if stable >= 3:
                return
        raise AssertionError('Tiles did not converge')
    settle()
    report = {'movements': json.loads((folder/'job.json').read_text())['movements'],
              'zoom': 1.25**6, 'renderer': viewport.renderer,
              'method': 'Board and Exposure; native paintEvent plus glFinish, excluding compositor/event latency; new tiles built during continuous pan, then same route revisited.'}
    bar = view.horizontalScrollBar()
    origin = bar.value()
    for label in ('new_area', 'revisit'):
        bar.setValue(origin)
        settle()
        builds = viewport.render_stats['overview_builds']
        view.samples = []
        for i in range(80):
            bar.setValue(origin+(i+1)*8)
            frame()
        values, view.samples = view.samples, None
        assert values
        report[label] = dict(summary(values), tiles_built=viewport.render_stats['overview_builds']-builds,
                             tile_budget_ms=viewport.frame_budget.seconds*1000)
        settle()
    report['image_cache_bytes'] = viewport.overviews.bytes
    report['gpu_cache_bytes'] = viewport.buffers.bytes
    destination = args.output
    destination.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2), flush=True)
    viewport.cleanup()
    view.close()


if __name__ == '__main__':
    main()
