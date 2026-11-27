"""Investigate scalar versus ufunc simplification without changing production code."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
import math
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
    import shapely
    from shapely.affinity import scale
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper, TOLERANCE
    import tracecam.isolation as isolation
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(args.source, origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1,
                       board_width=x1-x0+2, board_height=y1-y0+2)
    rx, ry = machine.laser_spot_x/2, machine.laser_spot_y/2
    guard = (2*TOLERANCE+.0001)/min(rx, ry)
    first = scale(scale(copper.geometry, xfact=1/rx, yfact=1/ry, origin=(0, 0)).buffer(
        (1+guard)/math.cos(math.pi/(4*isolation.RESOLUTION)), quad_segs=isolation.RESOLUTION),
        xfact=rx, yfact=ry, origin=(0, 0))
    source = first.simplify(isolation.CONTOUR_TOLERANCE/5, preserve_topology=True)

    def scalar_offset(source, lane, spacing):
        return source.buffer(lane*spacing, quad_segs=isolation.RESOLUTION).simplify(
            isolation.CONTOUR_TOLERANCE*4/5, preserve_topology=True).normalize()

    def ufunc_offset(source, lane, spacing):
        return shapely.simplify(source.buffer(lane*spacing, quad_segs=isolation.RESOLUTION),
            isolation.CONTOUR_TOLERANCE*4/5, preserve_topology=True).normalize()

    report = dict(source_sha256=copper.source_hash, shapely=shapely.__version__, offsets=[], generation=[])

    def save():
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')

    baseline = None
    for api, workers in [('scalar', 1), ('scalar', 4), ('ufunc', 1), ('ufunc', 4),
                         ('ufunc', 4), ('scalar', 4)]:
        function = scalar_offset if api == 'scalar' else ufunc_offset
        start = perf_counter()
        if workers == 1:
            geometries = [function(source, lane, settings.contour_offset) for lane in range(1, 5)]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                geometries = list(pool.map(lambda lane: function(source, lane, settings.contour_offset), range(1, 5)))
        elapsed = perf_counter()-start
        fingerprint = sha256(b''.join(g.wkb for g in geometries)).hexdigest()
        baseline = baseline or fingerprint
        assert fingerprint == baseline, 'Offset geometry changed'
        row = dict(api=api, workers=workers, wall_s=elapsed, output_sha256=fingerprint)
        report['offsets'].append(row)
        print(row, flush=True)
        save()

    for _ in range(2):
        with patch.object(isolation, '_offset_contour', ufunc_offset):
            start = perf_counter()
            plan = isolation.generate_isolation(copper, machine, settings)
            elapsed = perf_counter()-start
        digest = sha256()
        for path in plan.paths:
            digest.update(path.wkb)
        for move in plan.job.moves:
            digest.update(repr(move).encode())
        for shape in (plan.footprint, plan.inaccessible):
            digest.update(shape.wkb)
        digest.update(repr((plan.issues, plan.geometry_issues)).encode())
        row = dict(api='ufunc', wall_s=elapsed, output_sha256=digest.hexdigest())
        report['generation'].append(row)
        print(row, flush=True)
        save()
        del plan


if __name__ == '__main__':
    main()
