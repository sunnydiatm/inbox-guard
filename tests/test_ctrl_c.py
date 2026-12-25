"""Ctrl+C or an error while a script starts. A traceback would show the home folder."""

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
        raise {error}("CANARY")
    return real(name, *rest)

builtins.__import__ = stop
runpy.run_path({file!r}, run_name="__main__")
"""


@pytest.mark.parametrize(
    ("error", "text"),
    [
        ("KeyboardInterrupt", "Stopped.\n"),
        (
            "RuntimeError",
            "It failed unexpectedly and has stopped: RuntimeError. Start it again.\n",
        ),
    ],
)
@pytest.mark.parametrize("name", ["threading", "argparse", "inbox_guard.google_http"])
@pytest.mark.parametrize("script", ["sign_in.py", "watch.py"])
def test_no_traceback_during_the_imports(tmp_path, script, name, error, text):
    file = str(ROOT / "scripts" / script)
    code = INTERRUPTED.format(name=name, file=file, error=error)
    done = subprocess.run(
        [sys.executable, "-c", code],
        env=os.environ | {"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0
    assert (done.stdout, done.stderr) == ("", text)
    assert not list(tmp_path.iterdir())


# Runs a script as a program, with an error in another thread when it has imported all.
IN_A_THREAD = """
import runpy, sys, threading

def fail():
    raise RuntimeError("CANARY")

def fail_in_a_thread(*_):
    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()

import argparse
argparse.ArgumentParser.parse_args = fail_in_a_thread
runpy.run_path({file!r}, run_name="__main__")
"""


@pytest.mark.parametrize("script", ["sign_in.py", "watch.py"])
def test_no_traceback_from_a_thread(tmp_path, script):
    file = str(ROOT / "scripts" / script)
    done = subprocess.run(
        [sys.executable, "-c", IN_A_THREAD.format(file=file)],
        env=os.environ | {"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    # Without its options, the program then fails too.
    assert "AttributeError" in done.stderr
    assert "CANARY" not in done.stderr and "Traceback" not in done.stderr
    assert not list(tmp_path.iterdir())
