"""Measure path construction and validation without cProfile overhead."""
import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--runs', type=int, default=2)
    parser.add_argument('--contours', type=int, default=5)
    parser.add_argument('--path-tolerance', type=float, default=0.0005)
    parser.add_argument('--path-only', action='store_true', help='exclude burn footprint and preview preparation')
    args = parser.parse_args()
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    import tracecam.isolation as isolation
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    import_start = perf_counter()
    copper = load_copper(Path('examples/gerber/EVSE_potencia.GTL'), origin=(settings.origin_x, settings.origin_y))
    import_s = perf_counter()-import_start
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1, board_width=x1-x0+2, board_height=y1-y0+2,
                       contour_count=args.contours, path_tolerance=args.path_tolerance)
    original = isolation._contours
    original_clearance = isolation._clearance_violation
    report = dict(source_sha256=copper.source_hash, import_s=import_s,
                  contour_count=args.contours, contour_offset_mm=settings.contour_offset,
                  path_tolerance_mm=settings.path_tolerance,
                  include_footprint=not args.path_only, runs=[])
    for _ in range(args.runs):
        row = dict(path_construction_s=0, contour_wait_s=0, copper_clearance_s=0, clearance_calls=0)
        stages = {}
        def contours(*values, **kwargs):
            stages['contours'] = perf_counter()
            iterator = original(*values, **kwargs)
            while True:
                wait = perf_counter()
                try:
                    geometry = next(iterator)
                except StopIteration:
                    row['contour_wait_s'] += perf_counter()-wait
                    break
                row['contour_wait_s'] += perf_counter()-wait
                start = perf_counter()
                yield geometry
                row['path_construction_s'] += perf_counter()-start
        def clearance(*values, **kwargs):
            start = perf_counter()
            try:
                return original_clearance(*values, **kwargs)
            finally:
                row['copper_clearance_s'] += perf_counter()-start
                row['clearance_calls'] += 1
        def progress(value, label):
            stages[value] = perf_counter()
        with patch.object(isolation, '_contours', contours), \
                patch.object(isolation, '_clearance_violation', clearance):
            start = perf_counter()
            plan = isolation.generate_isolation(copper, machine, settings, on_progress=progress,
                                                include_footprint=not args.path_only)
            end = perf_counter()
        row.update(total_s=end-start, validation_s=end-stages[75])
        row.update(initial_clearance_s=stages['contours']-start,
                   path_construction_excluding_clearance_s=row['path_construction_s']-row['copper_clearance_s'],
                   final_geometry_s=stages[75]-stages[60])
        digest = sha256()
        for path in plan.paths:
            digest.update(path.wkb)
        for move in plan.job.moves:
            digest.update(repr(move).encode())
        for geometry in (plan.footprint, plan.inaccessible):
            if geometry is not None:
                digest.update(geometry.wkb)
        digest.update(repr((plan.issues, plan.geometry_issues)).encode())
        row.update(output_sha256=digest.hexdigest(), movements=len(plan.job.moves), loops=len(plan.paths))
        row.update(issues=plan.issues, warnings=plan.warnings)
        report['runs'].append(row)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(row, flush=True)
        del plan


if __name__ == '__main__':
    main()
