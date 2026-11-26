"""Profile a Gerber import and its subsequent CPU/GPU preview preparation."""
import argparse
import cProfile
import json
from pathlib import Path
import pstats
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=0, help='stop between objects after this many seconds')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    import tracecam.gerber as importer
    original = importer._shape
    count = 0
    start = perf_counter()

    def measured(*positional, **keywords):
        nonlocal count
        count += 1
        if count % 500 == 0:
            print('objects', count, 'elapsed_s', round(perf_counter()-start, 2), flush=True)
        if args.timeout and perf_counter()-start > args.timeout:
            raise TimeoutError('Import exceeded profiling time budget')
        return original(*positional, **keywords)

    importer._shape = measured
    profiler = cProfile.Profile()
    report = {'source': args.source.name}
    artwork = None
    try:
        artwork = profiler.runcall(importer.load_copper, args.source)
        report.update(objects=artwork.object_count, area=artwork.geometry.area,
                      bounds=artwork.source_bounds, warnings=artwork.warnings)
        (args.output / 'artwork.wkb').write_bytes(artwork.geometry.wkb)
    except TimeoutError as error:
        report['error'] = str(error)
    finally:
        report['import_s'] = perf_counter()-start
        report['shape_calls'] = count
        importer._shape = original
        profiler.dump_stats(str(args.output / 'import.prof'))
        with (args.output / 'import-profile.txt').open('w') as stream:
            pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(35)
        (args.output / 'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    if artwork is not None:
        from tracecam.ui import painter_path
        from tracecam.gpu import fill_mesh
        start = perf_counter()
        path = painter_path(artwork.geometry)
        report['painter_path_s'] = perf_counter()-start
        report['path_elements'] = path.elementCount()
        start = perf_counter()
        mesh = fill_mesh(artwork.geometry)
        report['gpu_mesh_s'] = perf_counter()-start
        report['gpu_bytes'] = len(mesh.vertices)
        (args.output / 'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
