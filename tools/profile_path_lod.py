"""Measure complex-board exposure line detail and native GPU frame times."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import statistics
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    os.environ['TRACECAM_RENDERER'] = 'gpu'
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    from tracecam.cli import parse_isolation_config
    from tracecam.gerber import load_copper
    from tracecam.isolation import generate_isolation
    from tracecam.gpu import line_mesh, select_line_detail
    from tracecam.ui import BoardView, motion_paths
    machine, settings = parse_isolation_config(json.loads(Path('examples/isolation.json').read_text()))
    copper = load_copper(args.source, origin=(settings.origin_x, settings.origin_y))
    x0, y0, x1, y1 = copper.geometry.bounds
    settings = replace(settings, board_x=x0-1, board_y=y0-1, board_width=x1-x0+2, board_height=y1-y0+2)
    print('Generating isolation', flush=True)
    plan = generate_isolation(copper, machine, settings)
    path, _ = motion_paths(plan.job)
    start = perf_counter()
    mesh = line_mesh(path, lod=True)
    report = {'source_sha256': copper.source_hash, 'settings': settings.__dict__,
              'prepare_s': perf_counter()-start, 'full_segments': mesh.count//6,
              'levels': [{'tolerance_mm': tolerance, 'segments': level.count//6,
                          'bytes': len(level.vertices)} for tolerance, level in mesh.levels]}
    print(json.dumps(report), flush=True)
    app = QApplication([])
    view = BoardView()
    view.resize(1000, 700)
    view.show()
    app.processEvents()
    if not view.gpu_enabled:
        raise RuntimeError(view.backend_message)
    def redraw():
        view.viewport().repaint()
        app.processEvents()
        viewport = view.viewport()
        if viewport.error:
            raise RuntimeError(viewport.error)
        viewport.makeCurrent()
        viewport.context().functions().glFinish()
        viewport.doneCurrent()
    report['frames'] = {}
    for name, selected in [('full', replace(mesh, levels=())), ('lod', mesh)]:
        view.display({'layers': {'Exposure': path}, 'gpu_meshes': {'Exposure': selected}}, {})
        view.fitInView(path.boundingRect(), Qt.KeepAspectRatio)
        view.expand_pan_area()
        for _ in range(3):
            redraw()
        scale = view.transform().m11()*view.viewport().devicePixelRatioF()
        chosen, index = select_line_detail(selected, scale)
        times = []
        for i in range(12):
            start = perf_counter()
            view.centerOn(path.boundingRect().center().x()+i*.1, path.boundingRect().center().y())
            redraw()
            times.append((perf_counter()-start)*1000)
        report['frames'][name] = {'median_ms': statistics.median(times), 'samples_ms': times,
                                 'segments': chosen.count//6, 'level': index, 'pixels_per_mm': scale}
    report['renderer'] = view.viewport().renderer
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report['frames'], indent=2), flush=True)
    view.close()


if __name__ == '__main__':
    main()
