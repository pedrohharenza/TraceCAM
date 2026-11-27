"""Low-overhead wall/CPU timings for shared work, offset workers and serial stages."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sys
import threading
from time import perf_counter, thread_time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    import shapely
    from shapely.geometry.base import BaseGeometry
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    import tracecam.isolation as isolation

    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(args.source, origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1,
                       board_width=x1-x0+2, board_height=y1-y0+2)
    original_contours, original_offset = isolation._contours, isolation._offset_contour
    report = dict(source_sha256=copper.source_hash, python=platform.python_version(),
                  shapely=shapely.__version__, logical_cpus=os.cpu_count(),
                  processor=platform.processor(), settings=asdict(settings), runs=[])
    baseline = None
    first_world = None
    for mode, workers in [('generation', 1), ('generation', 4), ('generation', 4),
                          ('generation', 1), ('contours_only', 1), ('contours_only', 4)]:
        result = dict(mode=mode, workers=workers, tasks=[], shared=[],
                      iterator_wait_s=0, path_processing_s=0)
        local = threading.local()
        progress_times = {}

        def operation(name, original):
            def measured(*values, **kwargs):
                task = getattr(local, 'task', None)
                caller = sys._getframe(1).f_code.co_name
                if task is None and caller != '_contours':
                    return original(*values, **kwargs)
                start, cpu = perf_counter(), thread_time()
                value = original(*values, **kwargs)
                timing = dict(operation=name, wall_s=perf_counter()-start,
                              thread_cpu_s=thread_time()-cpu)
                (task['operations'] if task is not None else result['shared']).append(timing)
                return value
            return measured

        def offset(source, lane, spacing):
            task = dict(lane=lane, start_s=perf_counter()-started, operations=[])
            local.task = task
            start, cpu = perf_counter(), thread_time()
            try:
                return original_offset(source, lane, spacing)
            finally:
                task.update(wall_s=perf_counter()-start, thread_cpu_s=thread_time()-cpu,
                            end_s=perf_counter()-started)
                result['tasks'].append(task)
                local.task = None

        def contours(first, count, spacing):
            nonlocal first_world
            first_world = first
            result['contours_start_s'] = perf_counter()-started
            iterator = original_contours(first, count, spacing, workers=workers)
            while True:
                start = perf_counter()
                try:
                    value = next(iterator)
                except StopIteration:
                    result['iterator_wait_s'] += perf_counter()-start
                    break
                result['iterator_wait_s'] += perf_counter()-start
                resume = perf_counter()
                yield value
                result['path_processing_s'] += perf_counter()-resume

        def progress(value, label):
            progress_times[value] = perf_counter()-started

        print(f'Starting {mode}, {workers} workers', flush=True)
        with ExitStack() as stack:
            for name in ('buffer', 'simplify', 'normalize'):
                stack.enter_context(patch.object(BaseGeometry, name,
                    operation(name, getattr(BaseGeometry, name))))
            stack.enter_context(patch.object(isolation, '_offset_contour', offset))
            stack.enter_context(patch.object(isolation, 'simplify', operation('simplify', isolation.simplify)))
            stack.enter_context(patch.object(isolation, '_contours', contours))
            started = perf_counter()
            if mode == 'generation':
                plan = isolation.generate_isolation(copper, machine, settings, on_progress=progress)
            else:
                shapes = list(contours(first_world, settings.contour_count, settings.contour_offset))
            result['total_s'] = perf_counter()-started
        result['tasks'].sort(key=lambda task: task['lane'])
        shared = sum(item['wall_s'] for item in result['shared'])
        result['shared_preparation_s'] = shared
        result['offset_wait_s'] = result['iterator_wait_s']-shared
        if mode == 'generation':
            result['stages'] = dict(laser_clearance_s=result['contours_start_s'],
                shared_contour_preparation_s=shared, offset_wait_s=result['offset_wait_s'],
                path_processing_s=result['path_processing_s'],
                inaccessible_with_concurrent_footprint_s=progress_times[70]-progress_times[60],
                footprint_join_and_job_s=progress_times[75]-progress_times[70],
                validation_and_return_s=result['total_s']-progress_times[75])
            digest = sha256()
            for path in plan.paths:
                digest.update(path.wkb)
            for move in plan.job.moves:
                digest.update(repr(move).encode())
            for shape in (plan.footprint, plan.inaccessible):
                digest.update(shape.wkb)
            digest.update(repr((plan.issues, plan.geometry_issues)).encode())
            result['output_sha256'] = digest.hexdigest()
            baseline = baseline or result['output_sha256']
            assert baseline == result['output_sha256'], 'Output changed'
            del plan
        else:
            del shapes
        report['runs'].append(result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps({key: result[key] for key in ('mode', 'workers', 'total_s',
                         'shared_preparation_s', 'offset_wait_s', 'path_processing_s')}), flush=True)


if __name__ == '__main__':
    main()
