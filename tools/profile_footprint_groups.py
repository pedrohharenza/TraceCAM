"""Measure complete grouped footprint calculation, including grouping and merge."""
import argparse
from dataclasses import replace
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
    parser.add_argument('--generation-only', action='store_true', help='compare complete generation instead of footprint timings')
    args = parser.parse_args()
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    import tracecam.isolation as isolation
    from shapely import make_valid
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(args.source, origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1, board_width=x1-x0+2, board_height=y1-y0+2)
    original = isolation._burn_footprint
    inputs = []
    def capture(*values):
        inputs.extend(values)
        return original(*values, workers=1)
    with patch.object(isolation, '_burn_footprint', capture):
        start = perf_counter()
        plan = isolation.generate_isolation(copper, machine, settings)
        serial_generation_s = perf_counter()-start
    if args.generation_only:
        start = perf_counter()
        grouped = isolation.generate_isolation(copper, machine, settings)
        grouped_generation_s = perf_counter()-start
        assert grouped.job == plan.job
        assert [p.wkb for p in grouped.paths] == [p.wkb for p in plan.paths]
        assert grouped.inaccessible.wkb == plan.inaccessible.wkb
        assert (grouped.issues, grouped.geometry_issues) == (plan.issues, plan.geometry_issues)
        difference = make_valid(grouped.footprint).symmetric_difference(make_valid(plan.footprint)).area
        assert difference < 1e-10, 'Covered area changed'
        report = dict(source_sha256=copper.source_hash, serial_generation_s=serial_generation_s,
                      grouped_generation_s=grouped_generation_s, difference_area_mm2=difference,
                      paths_movements_diagnostics_identical=True)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(report, flush=True)
        return
    baseline = make_valid(plan.footprint)
    report = dict(source_sha256=copper.source_hash, runs=[])
    print('Captured footprint inputs', flush=True)
    for workers in (1, 2, 4, 4, 1):
        start = perf_counter()
        footprint = original(*inputs, workers=workers)
        seconds = perf_counter()-start
        row = dict(workers=workers, seconds=seconds, valid=bool(footprint.is_valid),
                   difference_area_mm2=make_valid(footprint).symmetric_difference(baseline).area,
                   area_mm2=footprint.area)
        report['runs'].append(row)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(row, flush=True)


if __name__ == '__main__':
    main()
