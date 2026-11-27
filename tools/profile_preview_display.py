"""Native UI generation-to-frame-swap timing, including import and GPU drawing."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sys
import threading
from time import perf_counter, sleep
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT/'examples/gerber/EVSE_potencia.GTL')
    parser.add_argument('--output', type=Path, default=ROOT/'output/preview-display-profile')
    parser.add_argument('--runs', type=int, default=2)
    parser.add_argument('--contours', type=int, default=5)
    parser.add_argument('--path-tolerance', type=float, default=0.0005)
    parser.add_argument('--path-only', action='store_true', help='stop after the isolation path preview appears')
    args = parser.parse_args()
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    os.environ['TRACECAM_RENDERER'] = 'gpu'
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication
    import shapely
    import tracecam.ui as ui
    import tracecam.gpu as gpu
    import tracecam.gerber as gerber
    import tracecam.isolation as isolation
    from profile_rendering import memory
    config = json.loads((ROOT/'examples/isolation.json').read_text())
    config['isolation']['contour_count'] = args.contours
    config['isolation']['path_tolerance'] = args.path_tolerance
    # Fit the board outside measurement. Each measured window has an empty
    # application cache and imports the Gerber again through the real workflow.
    copper = gerber.load_copper(args.source, origin=(config['isolation']['origin_x'], config['isolation']['origin_y']))
    x0, y0, x1, y1 = copper.geometry.bounds
    config['isolation'].update(board_x=x0-1, board_y=y0-1, board_width=x1-x0+2, board_height=y1-y0+2)
    del copper
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setStyle('Fusion')
    report = dict(source_sha256=sha256(args.source.read_bytes()).hexdigest(), config=config,
                  python=platform.python_version(), qt=qVersion(), shapely=shapely.__version__,
                  notes='Start generation to Qt frameSwapped, then explicitly request the footprint. '
                        'First-frame paint includes glFinish. '
                        'Application/GL startup and board fitting excluded. Empty application cache per run; '
                        'filesystem/driver caches may be warm. Exports deferred as in production.', runs=[])
    if args.path_only:
        report['notes'] = report['notes'].replace('then explicitly request the footprint.',
                                                'without calculating the burn footprint.')

    for run in range(args.runs):
        row = dict(stages={}, milestones={}, paints={}, meshes=[], progress=[])
        local = threading.local()
        started = None

        def elapsed():
            return perf_counter()-started

        def timed(name, function):
            def measured(*values, **kwargs):
                start = perf_counter()
                value = function(*values, **kwargs)
                row['stages'].setdefault(name, []).append(perf_counter()-start)
                return value
            return measured

        class View(ui.BoardView):
            phase = None

            def display(self, result, visible, **kwargs):
                self.phase = 'full' if 'Burn footprint' in result['layers'] else 'paths'
                row['milestones'][self.phase+'_received_s'] = elapsed()
                start = perf_counter()
                super().display(result, visible, **kwargs)
                row['stages'][self.phase+'_scene_setup_s'] = [perf_counter()-start]

            def paintEvent(self, event):
                first = started is not None and self.phase and self.phase not in row['paints']
                start = perf_counter()
                super().paintEvent(event)
                if first:
                    if not self.gpu_enabled:
                        raise RuntimeError('GPU fallback during measurement')
                    self.viewport().makeCurrent()
                    self.viewport().context().functions().glFinish()
                    self.viewport().doneCurrent()
                    row['paints'][self.phase] = dict(paint_and_gpu_finish_s=perf_counter()-start,
                                                    completed_s=elapsed())

        class Window(ui.MainWindow):
            def show_error(self, message):
                row['error'] = str(message)

        original_prepare = ui.prepare
        original_gpu_display = ui.gpu_display
        original_footprint_display = ui.IsolationSnapshot.display

        def footprint_display(snapshot, *values, **kwargs):
            result = original_footprint_display(snapshot, *values, **kwargs)
            row['milestones']['full_worker_ready_s'] = elapsed()
            row['footprint_worker_s'] = result['footprint_seconds']
            return result

        def prepare(*values, **kwargs):
            on_paths = kwargs['on_paths']
            on_progress = kwargs['on_progress']
            def paths(value):
                row['milestones']['paths_worker_ready_s'] = elapsed()
                on_paths(value)
            def progress(value, stage):
                row['progress'].append(dict(value=value, stage=stage, elapsed_s=elapsed()))
                print(f'Run {run+1}: {value}% {stage} ({elapsed():.2f}s)', flush=True)
                on_progress(value, stage)
            kwargs.update(on_paths=paths, on_progress=progress)
            result = original_prepare(*values, **kwargs)
            row['milestones']['paths_worker_ready_s'] = elapsed()
            row['worker_generation_s'] = result['generation_seconds']
            row['worker_preview_s'] = result['preview_seconds'] - result['generation_seconds']
            row['issues'] = result['issues']
            row['summary'] = result['summary']
            return result

        def display(result, geometries):
            local.names = {id(value): name for name, value in geometries.items()}
            local.names.update({id(value): name for name, value in result['layers'].items()})
            try:
                return original_gpu_display(result, geometries)
            finally:
                local.names = {}

        def mesh(function):
            def measured(value, **kwargs):
                start = perf_counter()
                result = function(value, **kwargs)
                row['meshes'].append(dict(layer=local.names[id(value)], seconds=perf_counter()-start,
                                         bytes=gpu.mesh_bytes(result)))
                return result
            return measured

        with ExitStack() as stack:
            stack.enter_context(patch.object(ui, 'BoardView', View))
            stack.enter_context(patch.object(ui, 'prepare', prepare))
            stack.enter_context(patch.object(ui.IsolationSnapshot, 'display', footprint_display))
            stack.enter_context(patch.object(ui, 'gpu_display', display))
            for owner, name, label in ((gerber, 'load_copper', 'import_s'),
                                      (isolation, 'generate_isolation', 'isolation_s'),
                                      (ui, 'motion_paths', 'motion_paths_s'),
                                      (ui, 'painter_path', 'painter_paths_s')):
                stack.enter_context(patch.object(owner, name, timed(label, getattr(owner, name))))
            for name in ('fill_mesh', 'line_mesh'):
                stack.enter_context(patch.object(gpu, name, mesh(getattr(gpu, name))))
            window = Window()
            try:
                window.apply_config(config)
                window.source.setText(str(args.source))
                window.show()
                for _ in range(30):
                    app.processEvents()
                    sleep(.01)
                if not window.view.gpu_enabled or not window.view.viewport().isValid():
                    raise RuntimeError('Native GPU context unavailable: '+window.view.backend_message)
                viewport = window.view.viewport()
                row.update(renderer=viewport.renderer, viewport=[viewport.width(), viewport.height()],
                           dpr=viewport.devicePixelRatioF(), visible_layers=[name for name, check in window.checks.items() if check.isChecked()])
                def swapped():
                    phase = window.view.phase
                    if started is not None and phase in row['paints']:
                        row['milestones'].setdefault(phase+'_displayed_s', elapsed())
                viewport.frameSwapped.connect(swapped)
                started = perf_counter()
                window.start_generation('isolation')
                target_frame = 'paths_displayed_s' if args.path_only else 'full_displayed_s'
                while target_frame not in row['milestones'] and not row.get('error'):
                    app.processEvents()
                    if (not args.path_only and 'paths_displayed_s' in row['milestones'] and not window.busy
                            and 'footprint_requested_s' not in row['milestones']):
                        window.screen().grabWindow(window.winId()).save(str(args.output/f'run-{run+1}-paths.png'))
                        row['milestones']['footprint_requested_s'] = elapsed()
                        print(f'Run {run+1}: requesting burn footprint ({elapsed():.2f}s)', flush=True)
                        window.calculate_footprint()
                    if elapsed() > 300:
                        raise TimeoutError('Preview did not display within 300 seconds')
                    sleep(.005)
                if row.get('error') or viewport.error:
                    raise RuntimeError(row.get('error') or viewport.error)
                row['memory'] = memory()
                assert 'paths_displayed_s' in row['milestones'], 'No progressive path frame observed'
                assert not window.result['artifacts'], 'Exports should remain deferred'
                # Hash only after the measured frame, so verification does not
                # inflate preparation or display latency.
                snapshot = window.result['artifact_factory'].__self__
                digest = sha256()
                for path in snapshot.plan.paths:
                    digest.update(path.wkb)
                for move in snapshot.plan.job.moves:
                    digest.update(repr(move).encode())
                for shape in (snapshot.plan.footprint, snapshot.plan.inaccessible):
                    if shape is not None:
                        digest.update(shape.wkb)
                digest.update(repr((snapshot.plan.issues, snapshot.plan.geometry_issues)).encode())
                row['completed_plan_sha256'] = digest.hexdigest()
                # QWidget.grab can omit native OpenGL contents on Windows.
                # Capture the native composited window instead; grabFramebuffer
                # can also be blank for a QGraphicsView-owned GL viewport.
                row['gpu_buffer_count'] = len(viewport.buffers)
                assert row['gpu_buffer_count'] > 0, 'No GPU meshes uploaded'
                window.screen().grabWindow(window.winId()).save(str(args.output/f'run-{run+1}.png'))
                report['runs'].append(row)
                (args.output/'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
                print(json.dumps(row['milestones']), flush=True)
            finally:
                window.pool.waitForDone()
                window.close()
                window.deleteLater()
                app.processEvents()


if __name__ == '__main__':
    main()
