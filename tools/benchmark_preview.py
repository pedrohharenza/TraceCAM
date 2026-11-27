"""Measure preview latency, deferred export and process-setting cache reuse."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from time import perf_counter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-root', type=Path, default=Path('.'))
    parser.add_argument('--baseline', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--source', type=Path, default=Path('examples/gerber/EVSE_potencia.GTL'))
    args = parser.parse_args()
    sys.path.insert(0, str(args.package_root.resolve()))
    from tracecam import ui
    from tracecam.gerber import load_copper
    import platform
    import shapely
    config = json.loads(Path('examples/isolation.json').read_text())
    copper = load_copper(args.source, origin=(5, 5))
    x0, y0, x1, y1 = copper.geometry.bounds
    config['isolation'].update(board_x=x0-1, board_y=y0-1,
                               board_width=x1-x0+2, board_height=y1-y0+2)
    report = dict(source=args.source.name, source_sha256=copper.source_hash,
                  config=json.loads(json.dumps(config)), gpu_preparation=True,
                  python=platform.python_version(), shapely=shapely.__version__,
                  exports_in_preview=args.baseline, runs=[])
    kwargs = {} if args.baseline else dict(cache=ui.IsolationCache(), defer_exports=True)
    for label in ('cold', 'feed_change', 'power_change'):
        if label == 'feed_change':
            config['isolation']['feed'] += 100
        if label == 'power_change':
            config['isolation']['power'] += 10
        timing = dict(label=label)
        start = perf_counter()
        def paths_ready(_):
            timing['paths_s'] = perf_counter()-start
        result = ui.prepare(args.source, config, 'isolation', gpu=True, on_paths=paths_ready, **kwargs)
        timing['preview_s'] = perf_counter()-start
        start = perf_counter()
        artifacts = result['artifacts'] if args.baseline else result['artifact_factory']()
        timing['export_serialization_s'] = None if args.baseline else perf_counter()-start
        timing['hashes'] = {name: hashlib.sha256(value.encode()).hexdigest() for name, value in artifacts.items()}
        timing['issues'] = result['issues']
        report['runs'].append(timing)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(timing), flush=True)
    if not args.baseline:
        from shapely import STRtree
        from shapely.affinity import scale
        from tracecam.isolation import _clearance_violation, polygons, TOLERANCE
        _, plan = kwargs['cache'].value
        rx, ry = (config['machine'][key]/2 for key in ('laser_spot_x', 'laser_spot_y'))
        copper = scale(plan.copper, xfact=1/rx, yfact=1/ry, origin=(0, 0))
        paths = [scale(path, xfact=1/rx, yfact=1/ry, origin=(0, 0)) for path in plan.paths]
        threshold = 1 + TOLERANCE/min(rx, ry)
        report['clearance_trials'] = []
        for _ in range(3):
            start = perf_counter()
            original = [path.distance(copper) < threshold for path in paths]
            before = perf_counter()-start
            start = perf_counter()
            tree = STRtree(list(polygons(copper)))
            indexed = [_clearance_violation(path, tree, threshold) for path in paths]
            report['clearance_trials'].append(dict(before_s=before, after_s=perf_counter()-start,
                                                   identical=original == indexed))
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report['clearance_trials']), flush=True)


if __name__ == '__main__':
    main()
