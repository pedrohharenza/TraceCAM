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
        'units': 'mm', 'layer': ','.join(copper.file_function) or 'unspecified', 'mirrored': False,
        'file_polarity': copper.file_polarity, 'import_warnings': copper.warnings,
        'source_bounds': copper.source_bounds, 'translation': copper.translation,
        'placed_bounds': copper.preview_geometry.bounds, 'work_area': work_area,
        'object_count': copper.object_count, 'copper_area_mm2': copper.geometry.area,
        'curve_tolerance_mm': TOLERANCE,
        'note': 'Bounds describe the selected artwork. Source layer is not restricted. No laser paths generated.',
    }
    publish_artifacts({'copper.svg': preview_svg(copper, Path(source).name),
                       'import.json': json.dumps(report, indent=2) + '\n'}, output)
    return copper


def main(argv=None):
    parser = argparse.ArgumentParser(description="PCB laser calibration and Gerber artwork preview")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser('ui', help='open the desktop application')
    calibration = commands.add_parser("calibrate", help="export a calibration pattern, SVG, and settings")
    calibration.add_argument("--config", required=True, type=Path)
    calibration.add_argument("--output", required=True, type=Path, help="new output directory (must not exist)")
    preview = commands.add_parser('preview-gerber', help='import one Gerber artwork file and export SVG')
    preview.add_argument('--input', required=True, type=Path)
    preview.add_argument('--output', required=True, type=Path, help='new output directory')
    preview.add_argument('--origin', nargs=2, type=float, metavar=('X', 'Y'),
                         help='place lower-left artwork extent at X Y in mm; default preserves source coordinates')
    preview.add_argument('--work-area', nargs=2, type=float, metavar=('WIDTH', 'HEIGHT'),
                         help='validate placed copper within a positive work area in mm')
    isolation = commands.add_parser('isolate', help='generate outline isolation paths around Gerber artwork')
    isolation.add_argument('--input', required=True, type=Path)
    isolation.add_argument('--config', required=True, type=Path)
    isolation.add_argument('--output', required=True, type=Path, help='new output directory')
    args = parser.parse_args(argv)
    try:
        if args.command == 'ui':
            try:
                from .ui import main as ui_main
            except ImportError as error:
                raise ValueError('Desktop UI requires: python -m pip install -e ".[ui]"') from error
            return ui_main()
        if args.command == 'isolate':
            plan = export_isolation(args.input, args.config, args.output)
            if plan.issues:
                print(f'Isolation blocked: preview and report exported to {args.output}; no G-code written.')
                for issue in plan.issues:
                    print(f'  {issue}')
                for warning in plan.warnings:
                    print(f'  Warning: {warning}')
                return 2
            print(f'Exported {len(plan.paths)} isolation loops and {len(plan.job.moves)} movements to {args.output}')
            for warning in plan.warnings:
                print(f'  Warning: {warning}')
            return 0
        if args.command == 'preview-gerber':
            copper = export_copper(args.input, args.output, origin=args.origin, work_area=args.work_area)
            print(f'Imported {copper.object_count} objects; Gerber preview exported to {args.output}')
            return 0
        job = export_job(args.config, args.output)
    except (ValueError, OSError) as error:
        parser.exit(2, f"tracecam: {error}\n")
    print(f"Exported {len(job.samples)} samples and {len(job.moves)} movements to {args.output}")
    return 0


def export_isolation(source, config_path, output):
    config = json.loads(Path(config_path).read_text(encoding='utf-8'))
    copper, plan, settings = build_isolation(source, config)
    publish_artifacts(isolation_artifacts(source, copper, plan, settings), output)
    return plan


def parse_isolation_config(config):
    try:
        from .isolation import Isolation
    except ImportError as error:
        raise ValueError('Isolation requires installation: python -m pip install -e ".[gerber]"') from error
    if not isinstance(config, dict) or set(config) != {'machine', 'isolation'}:
        raise ValueError('config must contain exactly machine and isolation objects')
    if isinstance(config['isolation'], dict) and {'isolation_width', 'overlap'} & config['isolation'].keys():
        raise ValueError('replace isolation_width/overlap with contour_count (integer) and contour_offset (mm); passes repeats each outline in place')
    try:
        machine = Machine(**config['machine'])
        settings = Isolation(**config['isolation'])
    except TypeError as error:
        raise ValueError(f'invalid configuration fields: {error}') from error
    return machine, settings


def build_isolation(source, config, on_progress=None, *, include_footprint=True):
    machine, settings = parse_isolation_config(config)
    from .gerber import load_copper
    from .isolation import generate_isolation
    if on_progress:
        on_progress(5, 'Reading copper artwork')
    copper = load_copper(source, origin=(settings.origin_x, settings.origin_y),
                         work_area=(machine.width, machine.height))
    plan = generate_isolation(copper, machine, settings, on_progress=on_progress,
                              include_footprint=include_footprint)
    return copper, plan, settings


def isolation_artifacts(source, copper, plan, settings):
    from .isolation import preview, with_burn_footprint
    plan = with_burn_footprint(plan)
    report = {'source': Path(source).name, 'source_sha256': copper.source_hash,
              'file_function': copper.file_function, 'file_polarity': copper.file_polarity,
              'import_warnings': copper.warnings,
              'source_bounds': copper.source_bounds, 'translation': copper.translation,
              'units': 'mm', 'mirrored': False, 'gcode_exported': not plan.issues,
              'issues': plan.issues, 'warnings': plan.warnings, 'contours': plan.contour_count,
              'contour_offset_mm': settings.contour_offset, 'passes': settings.passes, 'loops': len(plan.paths),
              'overlap_percent': settings.overlap_percent,
              'etching_compensation_mm': settings.etching_compensation,
              'movements': len(plan.job.moves), 'inaccessible_boundary_mm': plan.inaccessible.length,
              'note': ('Unused copper remains. Contour spacing follows the elliptical spot and overlap percentage; '
                       'if overlap is null, the legacy physical-mm contour offset applies. '
                       'Loops can merge or disappear in tight spaces.')}
    artifacts = {'isolation.svg': preview(plan), 'report.json': json.dumps(report, indent=2) + '\n',
                 'settings.json': json.dumps({'machine': asdict(plan.job.machine), 'isolation': asdict(settings)}, indent=2) + '\n'}
    if not plan.issues:
        artifacts['isolation.gcode'] = gcode(plan.job)
    return artifacts
