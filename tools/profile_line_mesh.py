"""Time line mesh stages without per-call profiler overhead."""
from dataclasses import replace
import inspect
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracecam.cli import parse_isolation_config
from tracecam.gerber import load_copper
from tracecam.isolation import generate_isolation
from tracecam.ui import motion_paths
from tracecam import gpu


def main():
    machine, settings = parse_isolation_config(json.loads((ROOT/'examples/isolation.json').read_text()))
    copper = load_copper(ROOT/'examples/gerber/EVSE_potencia.GTL', origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, contour_count=50, board_x=x0-1, board_y=y0-1,
                       board_width=x1-x0+2, board_height=y1-y0+2)
    print('Generating 50-contour paths', flush=True)
    plan = generate_isolation(copper, machine, settings, include_footprint=False)
    path, _ = motion_paths(plan.job)
    report = dict(source_sha256=copper.source_hash, contours=50, movements=len(plan.job.moves),
                  path_elements=path.elementCount(), runs=[])
    # Insert timers at stage boundaries in the actual production function.
    # All geometry operations and their order remain unchanged.
    source = inspect.getsource(gpu.line_mesh)
    edits = {
        '    segments = []': '    started = perf_counter()\n    segments = []',
        '    mesh = _segment_mesh(segments)':
            "    row['extract_segments_s'] = perf_counter()-started\n"
            "    started = perf_counter()\n    mesh = _segment_mesh(segments)\n"
            "    row['full_mesh_s'] = perf_counter()-started",
        '        curves = [LineString(points) for points in paths]':
            "        started = perf_counter()\n        curves = [LineString(points) for points in paths]\n"
            "        row['construct_curves_s'] = perf_counter()-started",
        '            reduced = []':
            "            detail = dict(tolerance=tolerance)\n            started = perf_counter()\n"
            "            simplified = simplify(curves, tolerance, preserve_topology=True)\n"
            "            detail['simplify_s'] = perf_counter()-started\n"
            "            started = perf_counter()\n            reduced = []",
        '            for curve in simplify(curves, tolerance, preserve_topology=True):':
            '            for curve in simplified:',
        '            # Avoid storing nearly identical copies at adjacent zoom levels.':
            "            detail['extract_segments_s'] = perf_counter()-started\n"
            "            started = perf_counter()",
        '        mesh = replace(mesh, levels=tuple(levels))':
            "            detail['mesh_s'] = perf_counter()-started\n"
            "            row['levels'].append(detail)\n"
            "        mesh = replace(mesh, levels=tuple(levels))",
    }
    for old, new in edits.items():
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    for run in range(2):
        row = dict(levels=[])
        namespace = dict(vars(gpu), perf_counter=perf_counter, row=row)
        exec(compile(source, '<timed line_mesh>', 'exec'), namespace)
        start = perf_counter()
        mesh = namespace['line_mesh'](path, lod=True)
        row.update(total_s=perf_counter()-start, base_bytes=len(mesh.vertices)+sum(len(t.vertices) for t in mesh.tiles),
                   all_mesh_bytes=gpu.mesh_bytes(mesh))
        report['runs'].append(row)
        (ROOT/'docs/performance/line-mesh-50-contours.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(row), flush=True)
        del mesh


if __name__ == '__main__':
    main()
