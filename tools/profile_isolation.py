"""Profile isolation and preview preparation; does not export machine commands."""
import argparse
import cProfile
from dataclasses import asdict, replace
import json
from pathlib import Path
import platform
import pstats
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--config', type=Path, default=Path('examples/isolation.json'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fit-board', action='store_true', help='use artwork bounds plus 1 mm margin')
    parser.add_argument('--no-profile', action='store_true', help='measure wall time without profiling overhead')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from shapely.geometry.base import BaseGeometry
    import shapely
    from tracecam.cli import parse_isolation_config, isolation_artifacts
    from tracecam.gerber import load_copper
    import tracecam.isolation as isolation
    from tracecam.ui import painter_path, motion_paths, gpu_display

    machine, settings = parse_isolation_config(json.loads(args.config.read_text(encoding='utf-8')))
    report = {'source': args.source.name, 'python': platform.python_version(), 'shapely': shapely.__version__}
    def save():
        (args.output / 'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    def stage(name, function):
        print('Starting ' + name, flush=True)
        start = perf_counter()
        value = function()
        report[name + '_s'] = perf_counter() - start
        save()
        print(name, report[name + '_s'], flush=True)
        return value
    copper = stage('import', lambda: load_copper(args.source,
                   origin=(settings.origin_x, settings.origin_y), work_area=(machine.width, machine.height)))
    if args.fit_board:
        x0, y0, x1, y1 = copper.geometry.bounds
        settings = replace(settings, board_x=x0-1, board_y=y0-1,
                           board_width=x1-x0+2, board_height=y1-y0+2)
    report.update(source_sha256=copper.source_hash, objects=copper.object_count,
                  machine=asdict(machine), isolation=asdict(settings))
    save()
    timings = {}
    patches = []
    def instrument(owner, name):
        original = getattr(owner, name)
        def measured(*args, **kwargs):
            caller = sys._getframe(1)
            key = f'{Path(caller.f_code.co_filename).name}:{caller.f_lineno} {name}'
            start = perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                item = timings.setdefault(key, {'calls': 0, 'seconds': 0})
                item['calls'] += 1
                item['seconds'] += perf_counter()-start
        patches.append((owner, name, original))
        setattr(owner, name, measured)
    if not args.no_profile:
        for name in ('buffer', 'distance', 'difference', 'simplify', 'normalize', 'covers'):
            instrument(BaseGeometry, name)
        for name in ('unary_union', 'scale', 'simplify', 'validate_moves', '_validate_generated_paths'):
            instrument(isolation, name)
    report['profiling_enabled'] = not args.no_profile
    if not args.no_profile:
        report['profiling_note'] = (
            'cProfile covers the calling thread only; parallel contour work appears as waits. '
            'Geometry operation timers include workers and overlap; do not sum them as wall time.')
    profiler = cProfile.Profile()
    try:
        plan = stage('isolation', lambda: isolation.generate_isolation(copper, machine, settings)
                     if args.no_profile else profiler.runcall(isolation.generate_isolation, copper, machine, settings))
    finally:
        for owner, name, original in reversed(patches):
            setattr(owner, name, original)
        report['geometry_operations'] = dict(sorted(timings.items(), key=lambda pair: -pair[1]['seconds']))
        save()
        if not args.no_profile:
            profiler.dump_stats(str(args.output / 'isolation.prof'))
            with (args.output / 'isolation-profile.txt').open('w', encoding='utf-8') as stream:
                pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(50)
    report.update(loops=len(plan.paths), movements=len(plan.job.moves), issues=plan.issues)
    def prepare_paths():
        layers = {name: painter_path(shape) for name, shape in
                  [('Board', plan.board), ('Copper', plan.copper),
                   ('Burn footprint', plan.footprint), ('Problems', plan.inaccessible)]}
        layers['Exposure'], layers['Travel'] = motion_paths(plan.job)
        return layers
    layers = stage('preview_paths', prepare_paths)
    artifacts = stage('artifacts', lambda: isolation_artifacts(args.source, copper, plan, settings))
    report['artifact_bytes'] = {name: len(value.encode('utf-8')) for name, value in artifacts.items()}
    import tracecam.gpu as gpu
    originals = gpu.fill_mesh, gpu.line_mesh
    mesh_timings = []
    def timed_mesh(function):
        def measured(value, **kwargs):
            start = perf_counter()
            result = function(value, **kwargs)
            mesh_timings.append({'layer': list(layers)[len(mesh_timings)],
                                 'seconds': perf_counter()-start, 'bytes': len(result.vertices)})
            return result
        return measured
    gpu.fill_mesh, gpu.line_mesh = map(timed_mesh, originals)
    try:
        gpu_result = stage('gpu_preparation', lambda: gpu_display({'layers': layers},
              {'Copper': plan.copper, 'Burn footprint': plan.footprint}))
    finally:
        gpu.fill_mesh, gpu.line_mesh = originals
    report['gpu_layers'] = mesh_timings
    report['gpu_error'] = gpu_result.get('gpu_error')
    save()
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
