"""Start the Windows desktop app using this checkout's virtual environment."""

import ctypes
from pathlib import Path
import subprocess


def main():
    root = Path(__file__).resolve().parent
    python = root / ".venv" / "Scripts" / "pythonw.exe"
    try:
        subprocess.run([python, "-m", "tracecam", "ui"], cwd=root, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        message = (
            f"TraceCAM could not run using {python}.\n\n{error}\n\n"
            "Check the virtual environment and desktop dependencies. "
            "See Desktop application in README.md."
        )
        ctypes.windll.user32.MessageBoxW(None, message, "TraceCAM", 0x10)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
