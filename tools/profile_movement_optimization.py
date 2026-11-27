"""Compare validated movement simplification against the original rounded paths."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import numpy as np
    import shapely
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    from tracecam.isolation import generate_isolation
    machine, settings = parse_isolation_config(json.loads((ROOT/'examples/isolation.json').read_text()))
    copper = load_copper(ROOT/'examples/gerber/EVSE_potencia.GTL', origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, contour_count=50, board_x=x0-1, board_y=y0-1,
                       board_width=x1-x0+2, board_height=y1-y0+2)
    report = dict(source_sha256=copper.source_hash, machine=asdict(machine), settings=asdict(settings),
                  notes='Path-only generation. Accuracy checks and hashes run outside measured generation.', runs=[])
    original = None
    for tolerance in (0, .00025, .0005, .001, .0005):
        print(f'Generating with tolerance {tolerance} mm', flush=True)
        start = perf_counter()
        plan = generate_isolation(copper, machine, replace(settings, path_tolerance=tolerance), include_footprint=False)
        row = dict(tolerance_mm=tolerance, generation_s=perf_counter()-start,
                   movements=len(plan.job.moves), loops=len(plan.paths), issues=plan.issues, warnings=plan.warnings)
        if original is None:
            original = plan.paths
        assert len(plan.paths) == len(original), 'Loop count changed'
        def directed_deviation(a, b):
            ac, bc = shapely.get_coordinates(a), shapely.get_coordinates(b)
            samples = np.concatenate([ac, (ac[:-1]+ac[1:])/2])
            index = shapely.STRtree(shapely.linestrings(np.stack([bc[:-1], bc[1:]], axis=1)))
            _, distances = index.query_nearest(shapely.points(samples), return_distance=True, all_matches=False)
            return float(max(distances))
        # Spatial indexing avoids quadratic all-pairs Hausdorff calculations
        # on the large board outlines. Sample vertices and segment midpoints
        # in both directions; the production algorithm also reserves a proven
        # simplification + endpoint-rounding error budget for whole segments.
        row['max_sampled_deviation_mm'] = max(
            (max(directed_deviation(a, b), directed_deviation(b, a))
             for a, b in zip(original, plan.paths) if a.wkb != b.wkb), default=0)
        row['all_loops_closed_and_simple'] = all(p.is_ring for p in plan.paths)
        row['non_simple_original_loops_retained'] = sum(not p.is_ring for p in plan.paths)
        row['all_changed_loops_closed_and_simple'] = all(
            b.is_ring or a.wkb == b.wkb for a, b in zip(original, plan.paths))
        digest = sha256()
        for path in plan.paths:
            digest.update(path.wkb)
        row['paths_sha256'] = digest.hexdigest()
        assert row['max_sampled_deviation_mm'] <= tolerance + 1e-12
        assert not plan.issues
        assert row['all_changed_loops_closed_and_simple']
        report['runs'].append(row)
        (ROOT/'docs/performance/movement-optimization-50-contours.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(row), flush=True)
        del plan


if __name__ == '__main__':
    main()
