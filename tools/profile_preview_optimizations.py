"""Compare previous/current renderers on the same immutable heavy-board paths."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
import gc
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--contours', type=int, default=500)
    parser.add_argument('--optimized-only', action='store_true')
    args = parser.parse_args()
    os.environ.update(QT_QPA_PLATFORM='windows', TRACECAM_RENDERER='gpu')
    from PySide6.QtCore import QFile, QIODevice, QDataStream
    from PySide6.QtGui import QPainterPath
    from PySide6.QtWidgets import QApplication
    from tracecam.cli import build_isolation
    from tracecam.ui import BoardView, motion_paths, painter_path, gpu_display
    from tracecam import gpu
    from shapely import from_wkb
    from profile_rendering import summary
    output = ROOT/f'output/preview-optimizations-{args.contours}'
    output.mkdir(parents=True, exist_ok=True)
    config = json.loads((ROOT/'examples/isolation.json').read_text())
    config['isolation'].update(contour_count=args.contours, board_width=200, board_height=200)
    config_path = output/'config.json'
    geometry_path = output/'copper.wkb'
    paths_file = output/'paths.bin'
    if paths_file.exists() and config_path.exists() and json.loads(config_path.read_text()) == config:
        print('Reusing saved preview paths', flush=True)
        file = QFile(str(paths_file))
        assert file.open(QIODevice.OpenModeFlag.ReadOnly)
        stream = QDataStream(file)
        layers = {}
        for name in ('Board', 'Copper', 'Problems', 'Exposure', 'Travel'):
            path = QPainterPath()
            stream >> path
            layers[name] = path
        file.close()
        copper_shape = from_wkb(geometry_path.read_bytes())
        job = json.loads((output/'job.json').read_text())
    else:
        def progress(value, label):
            if value < 20 or value >= 60 or ' of ' not in label or int(label.split()[2]) % 25 == 0:
                print(value, label, flush=True)
        copper, plan, settings = build_isolation(ROOT/'examples/gerber/EVSE_potencia.GTL', config,
                                                 on_progress=progress, include_footprint=False)
        job = dict(movements=len(plan.job.moves), loops=len(plan.paths), issues=plan.issues,
                   source_sha256=copper.source_hash, settings=asdict(settings))
        layers = {name: painter_path(shape) for name, shape in
                  [('Board', plan.board), ('Copper', plan.copper), ('Problems', plan.inaccessible)]}
        layers['Exposure'], layers['Travel'] = motion_paths(plan.job)
        copper_shape = copper.geometry
        del plan
        file = QFile(str(paths_file))
        assert file.open(QIODevice.OpenModeFlag.WriteOnly)
        stream = QDataStream(file)
        for path in layers.values():
            stream << path
        file.close()
        geometry_path.write_bytes(copper_shape.wkb)
        config_path.write_text(json.dumps(config))
        (output/'job.json').write_text(json.dumps(job))
        print('Saved immutable preview paths', job['movements'], flush=True)
    # Reconstruct the pre-change renderer without checking out or modifying
    # the working tree; include the already-shipped solid-center shader fix.
    old_source = subprocess.check_output(['git', '-c', f'safe.directory={ROOT.as_posix()}',
                                         'show', 'HEAD:tracecam/gpu.py'], text=True, encoding='utf-8')
    old_source = old_source.replace('clamp(radius + 0.5 - distance, 0.0, 1.0)',
                                    '1.0 - smoothstep(radius, radius + 1.0, distance)')
    old_file = output/'baseline_gpu.py'
    old_file.write_text(old_source, encoding='utf-8')
    spec = importlib.util.spec_from_file_location('preview_baseline_gpu', old_file)
    baseline = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = baseline
    spec.loader.exec_module(baseline)
    app = QApplication([])
    report = dict(job=job, config=config, cases={},
                  method='Same saved paths, native OpenGL, glFinish included; 12 warm pan frames per zoom. Separate from external live-window event latency.')
    if args.optimized_only:
        report['cases']['baseline'] = json.loads((output/'results.json').read_text())['cases']['baseline']
    class TimedView(BoardView):
        def paintEvent(self, event):
            super().paintEvent(event)
            if self.gpu_enabled:
                self.viewport().makeCurrent()
                self.viewport().context().functions().glFinish()
                self.viewport().doneCurrent()
    for label, renderer in ([('optimized', gpu)] if args.optimized_only else [('baseline', baseline), ('optimized', gpu)]):
        print('Preparing', label, flush=True)
        with patch.dict(sys.modules, {'tracecam.gpu': renderer}):
            start = perf_counter()
            data = gpu_display({'layers': layers}, {'Copper': copper_shape})
            assert 'gpu_error' not in data, data.get('gpu_error')
            row = dict(prepare_s=perf_counter()-start, frames={})
            def nbytes(mesh):
                return len(mesh.vertices)+sum(nbytes(t) for t in getattr(mesh, 'tiles', ()))+sum(nbytes(v) for _, v in mesh.levels)
            row['mesh_bytes'] = sum(nbytes(m) for m in data['gpu_meshes'].values())
            view = TimedView()
            view.setWindowTitle('TraceCAM preview benchmark')
            dpr = view.devicePixelRatioF()
            view.resize(round(1700/dpr), round(1216/dpr))
            view.show()
            app.processEvents()
            assert view.gpu_enabled and view.viewport().isValid()
            view.display(data, {'Travel': False})
            app.processEvents()
            viewport = view.viewport()
            initial = view.transform()
            center = view.mapToScene(view.viewport().rect().center())
            row['renderer'] = viewport.renderer
            row['instanced'] = getattr(viewport, 'instanced', False)
            row['viewport'] = [viewport.width(), viewport.height(), dpr]
            def redraw():
                view.viewport().repaint()
                app.processEvents()
                assert not viewport.error, viewport.error
            for steps in (0, 6, 14, 22):
                view.setTransform(initial)
                view.scale(1.25**steps, 1.25**steps)
                view.centerOn(center)
                cold = perf_counter()
                redraw()
                cold_ms = (perf_counter()-cold)*1000
                for _ in range(3):
                    redraw()
                times = []
                before_segments = getattr(viewport, 'render_stats', {}).get('segments', 0)
                for index in range(12):
                    start = perf_counter()
                    bar = view.horizontalScrollBar()
                    bar.setValue(bar.value()+(3 if index%2 == 0 else -3))
                    redraw()
                    times.append((perf_counter()-start)*1000)
                result = summary(times)
                result['first_redraw_ms'] = cold_ms
                result['segments_drawn_during_samples'] = getattr(viewport, 'render_stats', {}).get('segments', 0)-before_segments
                row['frames'][str(steps)] = result
                print(label, steps, result, flush=True)
                view.screen().grabWindow(view.winId()).save(str(output/f'{label}-{steps}.png'))
            if label == 'optimized':
                row.update(gpu_cache_bytes=viewport.buffers.bytes, overview_cache_bytes=viewport.overviews.bytes,
                           overview_error=viewport.overview_error, stats=dict(viewport.render_stats))
                assert not viewport.overview_error, viewport.overview_error
            report['cases'][label] = row
            (output/'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            viewport.cleanup()
            view.close()
            view.deleteLater()
            app.processEvents()
            del view, viewport, data
            gc.collect()


if __name__ == '__main__':
    main()
