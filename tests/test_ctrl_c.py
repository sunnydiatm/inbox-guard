"""Ctrl+C while a script is still starting. A traceback would show the home folder."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Runs a script as a program, and stops it when it imports something.
INTERRUPTED = """
import builtins, runpy, sys
real = builtins.__import__

class Loud:
    def __del__(self):
        raise RuntimeError("CANARY")

def stop(name, *rest):
    if name == {name!r}:
        Loud()
        raise KeyboardInterrupt("CANARY")
    return real(name, *rest)

builtins.__import__ = stop
runpy.run_path({file!r}, run_name="__main__")
"""


@pytest.mark.parametrize("name", ["argparse", "inbox_guard.google_http"])
@pytest.mark.parametrize("script", ["sign_in.py", "watch.py"])
def test_no_traceback_during_the_imports(tmp_path, script, name):
    file = str(ROOT / "scripts" / script)
    done = subprocess.run(
        [sys.executable, "-c", INTERRUPTED.format(name=name, file=file)],
        env=os.environ | {"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0
    assert (done.stdout, done.stderr) == ("", "Stopped.\n")
    assert not list(tmp_path.iterdir())
