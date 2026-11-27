"""Compare sequential and concurrent final geometry calculations on one board."""
import argparse
from dataclasses import asdict, replace
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    import tracecam.isolation as isolation
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(args.source, origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1,
                       board_width=x1-x0+2, board_height=y1-y0+2)
    finish = isolation._finish_geometry
    report = dict(source_sha256=copper.source_hash, settings=asdict(settings), runs=[])
    baseline = None
    for parallel in (False, True, True, False):
        stages = {}
        def progress(value, label):
            stages[value] = perf_counter()
        with patch.object(isolation, '_finish_geometry', partial(finish, parallel=parallel)):
            start = perf_counter()
            plan = isolation.generate_isolation(copper, machine, settings, on_progress=progress)
            seconds = perf_counter()-start
        digest = sha256()
        for path in plan.paths:
            digest.update(path.wkb)
        for move in plan.job.moves:
            digest.update(repr(move).encode())
        for shape in (plan.footprint, plan.inaccessible):
            digest.update(shape.wkb)
        digest.update(repr((plan.issues, plan.geometry_issues)).encode())
        fingerprint = digest.hexdigest()
        baseline = baseline or fingerprint
        assert fingerprint == baseline, 'Parallel geometry changed output'
        row = dict(parallel=parallel, isolation_s=seconds, final_geometry_s=stages[75]-stages[60],
                   output_sha256=fingerprint, loops=len(plan.paths), movements=len(plan.job.moves))
        report['runs'].append(row)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(row), flush=True)
        del plan


if __name__ == '__main__':
    main()
