"""Command-line calibration export with an atomic new-directory publication."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
from uuid import uuid4

from .core import Calibration, Machine, generate
from .export import gcode, svg


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or set(config) != {"machine", "calibration"}:
        raise ValueError("config must contain exactly machine and calibration objects")
    try:
        return Machine(**config["machine"]), Calibration(**config["calibration"])
    except TypeError as error:
        raise ValueError(f"invalid configuration fields: {error}") from error


def export_job(config_path, output):
    machine, settings = load_config(config_path)
    job = generate(machine, settings)
    artifacts = {
        "calibration.gcode": gcode(job),
        "calibration.svg": svg(job),
        "settings.json": json.dumps({"machine": asdict(machine), "calibration": asdict(settings)}, indent=2) + "\n",
    }
    publish_artifacts(artifacts, output)
    return job


def publish_artifacts(artifacts, output):
    output = Path(output).absolute()
    if output.exists():
        raise ValueError(f"output directory already exists: {output}; choose a new directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Fail promptly on permission errors; Windows tempfile can repeatedly retry them.
    staging = output.parent / f".tracecam-{uuid4().hex}"
    staging.mkdir()
    try:
        for name, content in artifacts.items():
            (staging / name).write_text(content, encoding="utf-8", newline="\n")
        staging.rename(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def export_copper(source, output, *, origin=None, work_area=None):
    try:
        from .gerber import load_copper, preview_svg, TOLERANCE
    except ImportError as error:
        raise ValueError('Gerber support requires installation: python -m pip install -e ".[gerber]"') from error
    copper = load_copper(source, origin=origin, work_area=work_area)
    report = {
        'source': Path(source).name, 'source_sha256': copper.source_hash,
        'units': 'mm', 'layer': 'top copper', 'mirrored': False,
        'source_bounds': copper.source_bounds, 'translation': copper.translation,
        'placed_bounds': copper.geometry.bounds, 'work_area': work_area,
        'object_count': copper.object_count, 'copper_area_mm2': copper.geometry.area,
        'curve_tolerance_mm': TOLERANCE,
        'note': 'Bounds describe copper, not the board outline. No laser paths generated.',
    }
    publish_artifacts({'copper.svg': preview_svg(copper, Path(source).name),
                       'import.json': json.dumps(report, indent=2) + '\n'}, output)
    return copper


def main(argv=None):
    parser = argparse.ArgumentParser(description="PCB laser calibration and copper preview")
    commands = parser.add_subparsers(dest="command", required=True)
    calibration = commands.add_parser("calibrate", help="export a calibration pattern, SVG, and settings")
    calibration.add_argument("--config", required=True, type=Path)
    calibration.add_argument("--output", required=True, type=Path, help="new output directory (must not exist)")
    preview = commands.add_parser('preview-gerber', help='import one top copper Gerber and export SVG')
    preview.add_argument('--input', required=True, type=Path)
    preview.add_argument('--output', required=True, type=Path, help='new output directory')
    preview.add_argument('--origin', nargs=2, type=float, metavar=('X', 'Y'),
                         help='place lower-left copper extent at X Y in mm; default preserves source coordinates')
    preview.add_argument('--work-area', nargs=2, type=float, metavar=('WIDTH', 'HEIGHT'),
                         help='validate placed copper within a positive work area in mm')
    args = parser.parse_args(argv)
    try:
        if args.command == 'preview-gerber':
            copper = export_copper(args.input, args.output, origin=args.origin, work_area=args.work_area)
            print(f'Imported {copper.object_count} objects; copper preview exported to {args.output}')
            return 0
        job = export_job(args.config, args.output)
    except (ValueError, OSError) as error:
        parser.exit(2, f"tracecam: {error}\n")
    print(f"Exported {len(job.samples)} samples and {len(job.moves)} movements to {args.output}")
    return 0
