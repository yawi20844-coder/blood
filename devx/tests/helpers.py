"""Shared helpers for DEVX tests."""

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEVXC = ROOT / "devxc"
EXAMPLES = ROOT / "examples"


def run_source(source, args=(), extra_files=()):
    """Run DEVX source through the interpreter backend."""
    with tempfile.TemporaryDirectory() as tmp:
        prog = Path(tmp) / "prog.devx"
        prog.write_text(source, encoding="utf-8")
        files = [str(prog)] + [str(p) for p in extra_files]
        return subprocess.run(
            [sys.executable, str(DEVXC), "run", *files, "--", *args],
            capture_output=True, text=True, timeout=60,
        )


def check_source(source):
    with tempfile.TemporaryDirectory() as tmp:
        prog = Path(tmp) / "prog.devx"
        prog.write_text(source, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(DEVXC), "check", str(prog)],
            capture_output=True, text=True, timeout=60,
        )


def run_example(name, args=()):
    return subprocess.run(
        [sys.executable, str(DEVXC), "run", str(EXAMPLES / name), "--", *args],
        capture_output=True, text=True, timeout=120,
    )
