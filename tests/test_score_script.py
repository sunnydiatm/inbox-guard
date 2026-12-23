import re
import subprocess
import sys
from datetime import date

import pytest

from inbox_guard import datasets
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
from scripts import score as script
from tests.test_datasets import Corpus, mail, tar_bytes

# Made-up words without digits, so that each email is in a group of its own.
WORDS = [a + b for a in "abcdefgh" for b in "abcdefgh"]


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    """A made-up datasets folder, which the script reads in place of the real files."""
    corpus = Corpus(tmp_path)
    for label in ("good", "spam"):
        members = {
            word: mail(f"SECRET {label} {word}", f"SECRET {label} {word}")
            for word in WORDS
        }
        corpus.add(f"{label}.tar", tar_bytes(members), label=label, source=label)
    load = datasets.load_tuning
    monkeypatch.setattr(
        datasets, "load_tuning", lambda root: load(root, corpus.files, corpus.lock)
    )
    return corpus


def run(corpus, *arguments, name="keep-everything"):
    return script.main([name, "--datasets", str(corpus.root), *arguments])


def test_the_baseline_keeps_everything_and_names_itself(corpus, capfd):
    tuning = corpus_labels(corpus)
    assert run(corpus) == 0
    out = capfd.readouterr().out
    assert out.startswith("## Filter: keep-everything\n\nSplit: tuning\n")
    assert f"Scored: {tuning['good']} good and {tuning['spam']} spam" in out
    assert f"0 of {tuning['good']}, 0.00%" in out
    assert f"0 of {tuning['spam']}, 0.00%" in out


def corpus_paths(corpus):
    return corpus.root, corpus.files, corpus.lock


def corpus_labels(corpus):
    labels = [message.label for message in datasets.load_tuning(corpus.root)]
    assert 0 < len(labels) < 2 * len(WORDS)  # the rest is in the test set
    return {label: labels.count(label) for label in ("good", "spam")}


def test_the_script_never_loads_the_final_test_set(corpus, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the final test set was loaded")

    monkeypatch.setattr(datasets, "load_final_test_set_to_score_once", refuse)
    splits = []
    load = datasets._load
    monkeypatch.setattr(
        datasets,
        "_load",
        lambda split, *rest: splits.append(split) or load(split, *rest),
    )
    seen = []
    monkeypatch.setitem(
        FILTERS, "spy", lambda raw: seen.append(raw) or Decision(Verdict.KEEP, "")
    )
    assert run(corpus, name="spy") == 0
    assert run(corpus, "--spam-at-most", "3", name="spy") == 0
    assert splits == ["tuning", "tuning"]
    held_back = {m.raw for m in load("test", *corpus_paths(corpus), datasets.Counts())}
    assert held_back
    assert not held_back & set(seen)


def test_the_script_has_no_option_for_another_split(capfd):
    with pytest.raises(SystemExit):
        script.main(["--help"])
    options = set(re.findall(r"--[a-z-]+", capfd.readouterr().out))
    assert options == {"--help", "--spam-at-most", "--datasets"}


def test_spam_can_be_sampled(corpus, capfd):
    assert run(corpus, "--spam-at-most", "3") == 0
    out = capfd.readouterr().out
    assert "**This is a sample** of the spam, with at most 3 messages" in out
    assert f"Scored: {corpus_labels(corpus)['good']} good and 3 of " in out


@pytest.mark.parametrize("limit", ["0", "-1", "many"])
def test_a_bad_limit_is_refused(corpus, limit):
    with pytest.raises(SystemExit) as stopped:
        run(corpus, "--spam-at-most", limit)
    assert stopped.value.code


def test_an_unknown_filter_is_a_one_line_error(corpus, capfd):
    assert run(corpus, name="no-such-filter") == 1
    out, err = capfd.readouterr()
    assert out == ""
    assert err == "Failed: unknown filter. Use one of: keep-everything, lists\n"


def test_a_dataset_problem_is_a_one_line_error(corpus, capfd):
    (corpus.root / "good.tar").unlink()
    assert run(corpus) == 1
    out, err = capfd.readouterr()
    assert out == ""
    assert err.splitlines()[-1].startswith("Failed: good.tar is missing")
    assert str(corpus.root) not in err


def test_progress_is_counts_on_stderr_and_nothing_private_is_printed(
    corpus, capfd, monkeypatch
):
    def crash(raw):
        raise RuntimeError(raw)

    monkeypatch.setattr(script, "PROGRESS_SECONDS", 0)
    monkeypatch.setitem(FILTERS, "crash", crash)
    assert run(corpus, name="crash") == 0
    out, err = capfd.readouterr()
    total = sum(corpus_labels(corpus).values())
    assert err.splitlines()[-1] == f"Scoring email {total}"
    assert "Scoring" not in out
    assert "isn't valid" in out
    for private in ("SECRET", "example.com", str(corpus.root)):
        assert private not in out + err


@pytest.mark.parametrize(
    ("status", "words"),
    [("", "no uncommitted changes"), (" M a.py", "with uncommitted changes")],
)
def test_the_run_line_says_which_code_was_used(monkeypatch, status, words):
    answers = {"rev-parse": "abc1234", "status": status}
    monkeypatch.setattr(script, "_git", lambda command, *rest: answers[command])
    assert script.describe_run() == f"Run: {date.today()}, commit abc1234, {words}"


def test_a_missing_git_does_not_stop_the_run(monkeypatch):
    def fail(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", fail)
    assert script.describe_run() == f"Run: {date.today()}, commit unknown"


def test_a_user_setting_cannot_hide_a_new_file(tmp_path, monkeypatch):
    def git(*arguments):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        command = ["git", "-C", str(tmp_path), *identity, *arguments]
        subprocess.run(command, check=True, capture_output=True)

    git("init", "-q")
    git("config", "status.showUntrackedFiles", "no")
    git("-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "made up")
    monkeypatch.setattr(datasets, "REPO", tmp_path)
    assert script.describe_run().endswith(", no uncommitted changes")
    (tmp_path / "new.py").write_text("")
    assert script.describe_run().endswith(", with uncommitted changes")


def test_ctrl_c_and_unexpected_errors_while_reading_are_one_fixed_line(
    monkeypatch, capfd
):
    def stop_with(error):
        def load(root):
            raise error

        monkeypatch.setattr(datasets, "load_tuning", load)
        code = script.main(["keep-everything"])
        out, err = capfd.readouterr()
        assert out == ""
        return code, err.splitlines()[1:]

    assert stop_with(KeyboardInterrupt("SECRET")) == (130, ["Stopped by Ctrl-C"])
    assert stop_with(OSError("SECRET")) == (1, ["Failed: OSError"])


# Run as a program, because threads, __del__ and exit can't be seen from inside pytest.
NOISY = """
import atexit, logging, os, subprocess, sys, threading, time, warnings
sys.path.insert(0, {root!r})
from inbox_guard import datasets
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS

class Leaky:
    def __del__(self):
        raise ValueError("SECRET-DEL")

def crash():
    raise ValueError("SECRET-THREAD")

def late():
    time.sleep(0.3)
    print("SECRET-LATE", file=sys.stderr, flush=True)

kept = []
early = logging.StreamHandler(sys.stderr)  # holds the real stream

def noisy(raw):
    print("SECRET-OUT")
    print("SECRET-ERR", file=sys.stderr)
    sys.__stdout__.write("SECRET-BUFFERED")
    os.write(1, b"SECRET-FD")
    os.write(2, b"SECRET-FD")
    logging.warning("SECRET-LOG")
    early.emit(logging.makeLogRecord(dict(msg="SECRET-HANDLER")))
    warnings.warn("SECRET-WARNING")
    subprocess.run([sys.executable, "-c", "print('SECRET-CHILD')"])
    Leaky()
    kept.append(Leaky())
    atexit.register(print, "SECRET-EXIT")
    thread = threading.Thread(target=crash)
    thread.start()
    thread.join()
    threading.Thread(target=late).start()
    {ending}

FILTERS["noisy"] = noisy
message = datasets.Message("1", b"SECRET", "good", "made-up", "old")
datasets.load_tuning = lambda root: iter([message])
sys.argv = ["score.py", "noisy"]
import runpy
runpy.run_path({script!r}, run_name="__main__")
"""


@pytest.mark.parametrize(
    ("ending", "code", "last_error"),
    [
        ("return Decision(Verdict.KEEP, '')", 0, "Reading the tuning set"),
        ("raise KeyboardInterrupt", 130, "Stopped by Ctrl-C"),
        ("held = Leaky(); raise SystemExit('SECRET')", 1, "Failed: SystemExit"),
    ],
)
def test_nothing_a_filter_prints_reaches_the_screen(ending, code, last_error):
    root = str(datasets.REPO)
    program = NOISY.format(root=root, script=script.__file__, ending=ending)
    done = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True
    )
    assert done.returncode == code
    assert "SECRET" not in done.stdout + done.stderr
    assert "Traceback" not in done.stderr
    assert done.stderr.splitlines()[-1] == last_error
    assert ("**pass**" in done.stdout) is (code == 0)


# A second Ctrl-C used to arrive while the first was handled, and print a traceback.
STOPPED = """
import os, signal, sys
sys.path.insert(0, {root!r})
from inbox_guard import datasets
from inbox_guard.filters import FILTERS

write = os.write

def interrupted(file, data):
    if data.startswith((b"Stopped", b"Failed")):
        raise KeyboardInterrupt
    return write(file, data)

def stopped(raw):
    try:
        raise ValueError("SECRET")
    except ValueError:
        {ending}

FILTERS["stopped"] = stopped
message = datasets.Message("1", b"SECRET", "good", "made-up", "old")
datasets.load_tuning = lambda root: iter([message])
sys.argv = ["score.py", "stopped"]
import runpy
runpy.run_path({script!r}, run_name="__main__")
"""


@pytest.mark.parametrize(
    ("ending", "code", "last_error"),
    [
        ("os.kill(os.getpid(), signal.SIGINT)", 130, "Stopped by Ctrl-C"),
        (
            "os.write = interrupted; os.kill(os.getpid(), signal.SIGINT)",
            130,
            "Reading the tuning set",
        ),
        ("os.write = interrupted; raise SystemExit", 1, "Reading the tuning set"),
        (
            "os.write = interrupted; raise KeyboardInterrupt",
            1,
            "Reading the tuning set",
        ),
    ],
)
def test_a_second_ctrl_c_prints_no_traceback(ending, code, last_error):
    program = STOPPED.format(
        root=str(datasets.REPO), script=script.__file__, ending=ending
    )
    done = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True
    )
    assert done.stdout == ""
    assert done.stderr.splitlines()[-1] == last_error
    assert "SECRET" not in done.stderr
    assert "Traceback" not in done.stderr
    assert done.returncode == code


@pytest.mark.parametrize(("argument", "code"), [("--help", 0), ("--no-such", 2)])
def test_help_and_argument_errors_still_print(argument, code):
    done = subprocess.run(
        [sys.executable, script.__file__, argument], capture_output=True, text=True
    )
    assert done.returncode == code
    assert "usage: " in done.stdout + done.stderr
