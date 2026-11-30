"""Compare routing on/off from a saved clearing project without modifying it."""
import argparse
from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from time import perf_counter

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracecam.core import Machine, Travel, Expose
from tracecam.project import load_project
from tracecam.workspace import MaskSettings, aligned_layers, board_profile, generate_mask


def split_pads(job):
    pads = []
    for move in job.moves:
        if isinstance(move, Travel) and move.feed is None:
            pads.append([])
        pads[-1].append(move)
    return [tuple(pad) for pad in pads]


def measurements(job, pads):
    between = sum(math.hypot(a[-1].x-b[0].x, a[-1].y-b[0].y) for a, b in zip(pads, pads[1:]))
    all_off = sum(math.hypot(b.x-a.x, b.y-a.y) for a, b in zip(job.moves, job.moves[1:])
                  if isinstance(b, Travel))
    return dict(pads=len(pads), movements=len(job.moves),
                burn_movements=sum(isinstance(m, Expose) for m in job.moves),
                between_pad_travel_mm=between, all_laser_off_travel_mm=all_off)


def compare(path):
    project = load_project(path)
    workspace, config = project.get('workspace'), project['config']
    if not workspace or 'mask' not in config:
        raise ValueError('Use a saved area-clearing or inverted-clearing workspace.')
    settings = MaskSettings(**config['mask'])
    inverted = settings.interpretation == 'Mask material'
    operation = 'inverted' if inverted else 'clearing'
    sources = workspace['sources']
    artworks = aligned_layers(sources, workspace['anchor'], (settings.origin_x, settings.origin_y))
    selected = workspace['selected'].get(operation, workspace['selected'].get('mask', 0))
    boundary = workspace['boundary_index']
    profile = board_profile(sources, artworks, boundary) if boundary >= 0 else None
    results, timings = [], []
    for enabled in (False, True):
        started = perf_counter()
        result = generate_mask(artworks[selected], Machine(**config['machine']),
                               replace(settings, optimize_travel=enabled), profile,
                               inverted=inverted, include_footprint=False)
        timings.append(perf_counter()-started)
        results.append(result)
    before, after = (r[0] for r in results)
    old_pads, new_pads = split_pads(before), split_pads(after)
    checks = dict(identical_pad_movements=Counter(old_pads) == Counter(new_pads),
                  same_first_pad=old_pads[:1] == new_pads[:1],
                  identical_heat_reports=Counter(before.heat_reports) == Counter(after.heat_reports),
                  identical_openings=results[0][1].equals(results[1][1]),
                  identical_warnings=results[0][3] == results[1][3])
    old, new = measurements(before, old_pads), measurements(after, new_pads)
    checks['distance_not_increased'] = new['between_pad_travel_mm'] <= old['between_pad_travel_mm'] + 1e-8
    if not all(checks.values()):
        raise AssertionError(checks)
    return dict(source=sources[selected].name, source_sha256=sha256(sources[selected].data).hexdigest(),
                project_sha256=sha256(Path(path).read_bytes()).hexdigest(), operation=operation,
                machine=config['machine'], settings=asdict(replace(settings, optimize_travel=False)),
                measurement='Euclidean distance; excludes the initial machine approach and final parking. '
                            'Does not predict time savings or inter-pad thermal behavior.',
                before=old, after=new, reduction_percent=after.travel_report.reduction_percent,
                generation_seconds=dict(before=timings[0], after=timings[1]),
                opening_order=after.travel_report.opening_order, checks=checks)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = compare(args.project)
    payload = json.dumps(result, indent=2, allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(payload, encoding='utf-8')
    print(json.dumps({k: result[k] for k in ('source', 'before', 'after', 'reduction_percent', 'checks')}, indent=2))
