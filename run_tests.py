"""Run unittest with ANSI-colored status labels and its normal exit codes."""

import os
from pathlib import Path
import re
import sys
import unittest


class ColoredStream:
    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        # Match status output only, leaving test names and tracebacks untouched.
        if "NO_COLOR" not in os.environ:
            text = re.sub(r"^(ok|OK)(?=\s|$)", r"\033[32m\1\033[0m", text)
            text = re.sub(r"^(FAIL|FAILED|ERROR|unexpected success)(?=\s|:|$)",
                          r"\033[31m\1\033[0m", text)
            text = re.sub(r"^(skipped|expected failure)(?=\s|$)",
                          r"\033[33m\1\033[0m", text)
        return self.stream.write(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


class ColoredRunner(unittest.TextTestRunner):
    def __init__(self, *args, **kwargs):
        kwargs["stream"] = ColoredStream(kwargs.get("stream") or sys.stderr)
        super().__init__(*args, **kwargs)


if __name__ == "__main__":
    arguments = sys.argv[1:] or ["discover", "-s", str(Path(__file__).parent / "tests"), "-v"]
    unittest.main(module=None, argv=[sys.argv[0], *arguments], testRunner=ColoredRunner)
