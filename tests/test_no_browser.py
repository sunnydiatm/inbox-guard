"""No test can open a real browser. The block is in conftest.py.

The programs here don't exist, so nothing would open even if the block failed.
"""

import os
import subprocess
import webbrowser

import pytest
from conftest import starts_a_browser

NONE = "/nonexistent/"


@pytest.mark.parametrize(
    "start",
    [
        lambda: subprocess.run([NONE + "osascript"], input=b""),
        lambda: subprocess.Popen(NONE + "open https://example.com", shell=True),
        lambda: subprocess.run(["env", NONE + "xdg-open", "https://example.com"]),
        lambda: subprocess.run(["renamed"], executable=NONE + "osascript"),
        lambda: os.popen(NONE + "osascript", "w"),
        lambda: os.system(NONE + "firefox https://example.com"),
        lambda: os.posix_spawn(NONE + "open", ["open"], {}),
        lambda: webbrowser.GenericBrowser(NONE + "other").open("https://example.com"),
    ],
)
def test_every_way_to_open_a_browser_is_blocked(start):
    with pytest.raises(AssertionError, match="a test tried to open a browser"):
        start()


def test_the_real_programs_are_on_the_list():
    for program in ("/usr/bin/osascript", "/usr/bin/open", "/usr/bin/xdg-open"):
        assert starts_a_browser("subprocess.Popen", (program, [program], None, None))


def test_other_programs_still_run():
    for program in ("openssl", "/usr/bin/git", "bsdtar", "uv"):
        event = (program, [program, "--opened", "reopen.txt"], None, None)
        assert not starts_a_browser("subprocess.Popen", event)
    assert subprocess.run(["/bin/echo", "x"], capture_output=True).stdout == b"x\n"
