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
    return job


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate PCB ink-removal calibration files")
    commands = parser.add_subparsers(dest="command", required=True)
    calibration = commands.add_parser("calibrate", help="export a calibration pattern, SVG, and settings")
    calibration.add_argument("--config", required=True, type=Path)
    calibration.add_argument("--output", required=True, type=Path, help="new output directory (must not exist)")
    args = parser.parse_args(argv)
    try:
        job = export_job(args.config, args.output)
    except (ValueError, OSError) as error:
        parser.exit(2, f"tracecam: {error}\n")
    print(f"Exported {len(job.samples)} samples and {len(job.moves)} movements to {args.output}")
    return 0
