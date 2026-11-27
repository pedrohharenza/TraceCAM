"""Compare complete generation with path-only generation plus deferred footprint."""
import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    from tracecam.isolation import generate_isolation, with_burn_footprint
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(Path('examples/gerber/EVSE_potencia.GTL'), origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1, board_width=x1-x0+2, board_height=y1-y0+2)
    start = perf_counter()
    eager = generate_isolation(copper, machine, settings)
    eager_s = perf_counter()-start
    print('Complete generation:', eager_s, flush=True)
    start = perf_counter()
    deferred = generate_isolation(copper, machine, settings, include_footprint=False)
    paths_s = perf_counter()-start
    assert deferred.footprint is None
    print('Path-only generation:', paths_s, flush=True)
    start = perf_counter()
    full = with_burn_footprint(deferred)
    footprint_s = perf_counter()-start
    assert full.job == eager.job
    assert [p.wkb for p in full.paths] == [p.wkb for p in eager.paths]
    assert full.footprint.wkb == eager.footprint.wkb
    assert full.inaccessible.wkb == eager.inaccessible.wkb
    assert (full.issues, full.geometry_issues) == (eager.issues, eager.geometry_issues)
    digest = sha256()
    for path in full.paths:
        digest.update(path.wkb)
    for move in full.job.moves:
        digest.update(repr(move).encode())
    for geometry in (full.footprint, full.inaccessible):
        digest.update(geometry.wkb)
    digest.update(repr((full.issues, full.geometry_issues)).encode())
    report = dict(source_sha256=copper.source_hash, eager_generation_s=eager_s,
                  deferred_generation_s=paths_s, deferred_footprint_s=footprint_s,
                  output_sha256=digest.hexdigest(), exact_outputs_match=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(report, flush=True)


if __name__ == '__main__':
    main()
