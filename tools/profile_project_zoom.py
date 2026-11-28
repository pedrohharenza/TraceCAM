"""Profile saved preview geometry without regenerating or modifying a project."""
import argparse
import cProfile
from collections import defaultdict
import inspect
import json
import os
import pstats
from pathlib import Path
import sys
import textwrap
from time import perf_counter
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(QT_QPA_PLATFORM='windows', TRACECAM_RENDERER='gpu')
from PySide6.QtWidgets import QApplication
from tracecam import gpu
from tracecam.project import read_path
from tracecam.ui import BoardView
from profile_rendering import summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--overview', type=int, choices=(512, 1024), default=1024)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    # Change only the benchmark process; leave application source untouched.
    source = textwrap.dedent(inspect.getsource(gpu.GPUViewport.overview))
    namespace = dict(vars(gpu))
    exec(source.replace('math.log(1024/max(', f'math.log({args.overview}/max('), namespace)
    gpu.GPUViewport.overview = namespace['overview']
    app = QApplication([])
    with ZipFile(args.project) as archive:
        manifest = json.loads(archive.read('project.json'))
        def mesh(meta):
            return gpu.Mesh(archive.read(meta['entry']), meta['count'], tuple(meta['bounds']),
                            meta['lines'], tuple((t, mesh(m)) for t, m in meta['levels']),
                            tuple(mesh(m) for m in meta['tiles']))
        data = dict(layers={name: read_path(archive.read(f'layers/{i}.path'))
                            for i, name in enumerate(manifest['layers'])},
                    gpu_meshes={name: mesh(m) for name, m in manifest['meshes'].items()})
    measurements = defaultdict(list)
    for name in ('build_overview_tile', 'draw_meshes'):
        original = getattr(gpu.GPUViewport, name)
        def timed(self, *a, _fn=original, _name=name, **kw):
            start = perf_counter()
            try:
                return _fn(self, *a, **kw)
            finally:
                measurements[_name].append((perf_counter()-start)*1000)
        setattr(gpu.GPUViewport, name, timed)
    original_fragments = gpu.cached_overview_fragments
    def fragments(*a, **kw):
        start = perf_counter()
        try:
            return original_fragments(*a, **kw)
        finally:
            measurements['fallback_lookup'].append((perf_counter()-start)*1000)
    gpu.cached_overview_fragments = fragments
    class TimedView(BoardView):
        def paintEvent(self, event):
            start = perf_counter()
            super().paintEvent(event)
            self.viewport().makeCurrent()
            self.viewport().context().functions().glFinish()
            self.viewport().doneCurrent()
            measurements['paint'].append((perf_counter()-start)*1000)
    view = TimedView()
    view.setWindowTitle('TraceCAM saved-project zoom profiling')
    view.resize(1356, 969)
    view.show()
    app.processEvents()
    assert view.gpu_enabled
    view.display(data, manifest['view']['visible'])
    vp = view.viewport()
    initial = view.transform()
    center = view.mapToScene(vp.rect().center())
    report = dict(project=str(args.project), summary=manifest['result']['summary'],
                  overview_px=args.overview, visible=manifest['view']['visible'],
                  renderer=vp.renderer, viewport=[vp.width(), vp.height(), vp.devicePixelRatioF()],
                  method='Saved project geometry; separate native window, paint plus glFinish; excludes compositor/input latency.', cases=[])
    def frame():
        vp.repaint()
        app.processEvents()
        assert not vp.error and not vp.overview_error, (vp.error, vp.overview_error)
    def stats():
        return {k: dict(summary(v), total_ms=sum(v)) for k, v in measurements.items() if v}
    for step in (0, 2, 4, 6, 8, 10, 12, 14):
        view.setTransform(initial)
        view.scale(1.25**step, 1.25**step)
        view.centerOn(center)
        measurements.clear()
        builds = vp.render_stats['overview_builds']
        start = perf_counter()
        stable = 0
        for n in range(1200):
            before = vp.render_stats['overview_builds']
            frame()
            if before == vp.render_stats['overview_builds'] and vp.pending_overview is None and vp.pending_backdrop is None:
                stable += 1
            else:
                stable = 0
            if stable >= 4:
                break
        row = dict(step=step, zoom=1.25**step, settle_ms=(perf_counter()-start)*1000,
                   converged=stable >= 4, cold=stats(), tiles_built=vp.render_stats['overview_builds']-builds)
        measurements.clear()
        for n in range(20):
            frame()
        row['warm'] = stats()
        measurements.clear()
        bar = view.horizontalScrollBar()
        origin = bar.value()
        for n in range(40):
            bar.setValue(origin+(n+1)*8)
            frame()
        row['pan'] = stats()
        row['cache_mib'] = vp.overviews.bytes/1024**2
        row['backdrop_mib'] = sum(c.bytes for c in vp.backdrops.values())/1024**2
        row['detail_levels'] = {name: gpu.select_line_detail(m, view.transform().m11()*vp.devicePixelRatioF())[1]
                                for name, m in data['gpu_meshes'].items() if m.lines}
        report['cases'].append(row)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2))
        print(json.dumps(row), flush=True)
    def sweep():
        for step in list(range(13))+list(reversed(range(13))):
            view.setTransform(initial)
            view.scale(1.25**step, 1.25**step)
            view.centerOn(center)
            frame()
    measurements.clear()
    sweep()
    report['continuous_zoom'] = stats()
    measurements.clear()
    profiler = cProfile.Profile()
    profiler.enable()
    sweep()
    profiler.disable()
    report['instrumented_zoom'] = stats()
    args.output.write_text(json.dumps(report, indent=2))
    with args.output.with_suffix('.profile.txt').open('w') as output:
        pstats.Stats(profiler, stream=output).strip_dirs().sort_stats('cumulative').print_stats(45)
    vp.cleanup()
    view.close()


if __name__ == '__main__':
    main()
