"""Compare original and optimized contour generation on one imported board."""
import argparse
from dataclasses import replace
import json
from hashlib import sha256
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--optimized-only', action='store_true', help='skip the original baseline for tuning')
    args = parser.parse_args()
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    import tracecam.isolation as isolation
    from shapely import get_num_coordinates
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(args.source, origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1, board_width=x1-x0+2, board_height=y1-y0+2)
    optimized = isolation._contours
    def original(first, count, offset):
        for lane in range(count):
            geometry = first if lane == 0 else first.buffer(lane*offset, quad_segs=isolation.RESOLUTION)
            yield geometry.simplify(isolation.CONTOUR_TOLERANCE, preserve_topology=True).normalize()
    report = {'source_sha256': copper.source_hash, 'settings': settings.__dict__, 'cases': {}}
    first_paths = None
    for name, function in [('before', original), ('after', optimized)]:
        if args.optimized_only and name == 'before':
            continue
        timing = {'contours_s': 0, 'vertices': []}
        def measured(*args):
            iterator = iter(function(*args))
            while True:
                start = perf_counter()
                try:
                    geometry = next(iterator)
                except StopIteration:
                    break
                timing['contours_s'] += perf_counter()-start
                timing['vertices'].append(int(get_num_coordinates(geometry)))
                yield geometry
        isolation._contours = measured
        try:
            start = perf_counter()
            plan = isolation.generate_isolation(copper, machine, settings)
            timing.update(isolation_s=perf_counter()-start, loops=len(plan.paths),
                          movements=len(plan.job.moves), issues=plan.issues,
                          inaccessible_sha256=sha256(plan.inaccessible.wkb).hexdigest())
            # The innermost contours and their gap diagnostics should be identical.
            if first_paths is None:
                first_paths = plan.inaccessible.wkb
            else:
                timing['identical_gap_geometry'] = first_paths == plan.inaccessible.wkb
        finally:
            isolation._contours = optimized
        report['cases'][name] = timing
        print(name, json.dumps({k: v for k, v in timing.items() if k != 'inaccessible_wkb'}), flush=True)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
