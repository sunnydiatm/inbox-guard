"""Attacks on the only try at the final test set. All mail, files and repos are made up.

The program that is started runs from a copy with its own list of files, so it can't
reach the real set.
"""

import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from inbox_guard import datasets, local_model
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
from scripts import score as tuning_script
from scripts import score_final as script
from tests.test_datasets import Corpus, mail, tar_bytes
from tests.test_local_model import FakeOllama, answer
from tests.test_score_final import Setup, commit, git, make_corpus

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIDENCE = local_model.confidence  # before Setup replaces it
REAL_CHECK = local_model.require_model
REAL_VERSION = local_model.ollama_version


@pytest.fixture
def setup(tmp_path, monkeypatch, capfd):
    return Setup(tmp_path, monkeypatch, capfd)


# One email against the whole run


def test_an_email_that_the_model_answers_with_nothing_does_not_block_the_run(
    setup, monkeypatch
):
    """The model works, but its first token for one email is "end of turn".

    Ollama 0.40.14 sends probabilities only along with text, so this reply has none. An
    email can ask for it ("reply with nothing"). It gives the same reply every time, and
    the code may not change after the start, so the only try could never be finished.
    """
    target = setup.messages[10].raw.split(b"\n\n")[1].decode().strip()
    ollama = FakeOllama()
    questions = []

    def ask(text):
        questions.append(text)
        ollama.reply = answer("A", A=-0.1, B=-3.0)
        if text.endswith(target):
            message = {"role": "assistant", "content": ""}
            ollama.reply = {"message": message, "done": True, "done_reason": "stop"}
        return REAL_CONFIDENCE(text)

    monkeypatch.setattr(local_model, "PORT", ollama.port)
    monkeypatch.setattr(local_model, "require_model", REAL_CHECK)
    monkeypatch.setattr(local_model, "confidence", ask)
    try:
        codes = [setup.run() for _ in range(3)]
    finally:
        ollama.close()
    assert any(question.endswith(target) for question in questions)
    assert codes[-1] == 0, f"stuck after {len(set(questions))} emails: {setup.err}"


def test_a_model_too_slow_for_real_emails_is_an_outage(setup, monkeypatch):
    """After 5 emails, everything longer than the made-up question times out.

    A busy Mac or too little memory can do this, as the question is much shorter than
    most emails. If each email is then saved as an error, the only try is wasted.
    """
    healthy = local_model.confidence
    slow = True

    def confidence(text):
        if slow and len(setup.asked) >= 5 and len(text) > 80:
            raise local_model.ModelError(local_model.Problem.UNREACHABLE)
        return healthy(text)

    monkeypatch.setattr(local_model, "confidence", confidence)
    code = setup.run()
    _, *lines = map(json.loads, setup.progress.read_text().splitlines())
    errors = [line for line in lines if line[2]]
    assert len(errors) <= 5, f"{len(errors)} of {len(setup.messages)} saved as errors"
    assert code == 1
    slow = False
    assert setup.run() == 0


def test_an_odd_version_of_ollama_stays_out_of_the_files(setup, monkeypatch):
    ollama = FakeOllama()
    monkeypatch.setattr(local_model, "PORT", ollama.port)
    monkeypatch.setattr(local_model, "ollama_version", REAL_VERSION)
    try:
        for version in ("SECRET words", "SECRET\n", ["SECRET"], "S" * 51):
            ollama.raw_reply = json.dumps({"version": version}).encode()
            assert setup.run() == 0  # run() looks for SECRET on the screen
            assert json.loads(setup.record.read_text())["ollama"] == "unknown"
            assert b"SECRET" not in b"".join(setup.files())
            setup.forget()  # a finished run no longer asks for the version
        ollama.raw_reply = b"SECRET"
        assert setup.refused("Ollama's reply can't be read")
    finally:
        ollama.close()


@pytest.mark.parametrize("seed", range(3))
def test_random_outages_and_stops_never_change_the_report(setup, monkeypatch, seed):
    """Stubborn emails first, in a row and last, with failures and Ctrl-C at random."""
    setup.break_on(0, 1, 20, 30, 31, -1)
    assert setup.run() == 0
    expected, errors = setup.out, setup.saved_errors()
    assert len(errors) == 6
    setup.forget()
    chance = random.Random(seed)

    def confidence(text):
        number = chance.random()
        if number < 0.03:
            raise KeyboardInterrupt
        if number < 0.08:
            raise local_model.ModelError(local_model.Problem.UNREACHABLE)
        if number < 0.1:
            return None if text == script.MADE_UP_EMAIL else setup.confidence(text)
        return setup.confidence(text)

    monkeypatch.setattr(local_model, "confidence", confidence)
    assert any(setup.run() == 0 for _ in range(200))
    assert setup.out == expected
    assert setup.saved_errors() == errors


def test_a_kept_report_is_not_shown_for_other_results(setup):
    assert setup.run() == 0
    expected, asked = setup.out, len(setup.asked)
    kept = setup.corpus.root / script.FINISHED
    assert "SECRET" not in kept.read_text()
    saved = setup.progress.read_bytes()
    lines = saved.splitlines(keepends=True)
    changed = json.loads(lines[-1])
    changed[1] = "keep" if changed[1] == "filter" else "filter"
    setup.progress.write_bytes(
        b"".join(lines[:-1]) + json.dumps(changed).encode() + b"\n"
    )
    assert setup.run() == 0
    assert setup.out != expected
    setup.progress.write_bytes(b"".join(lines[:-2]))
    assert setup.run() == 0
    assert setup.out == expected
    assert len(setup.asked) == asked + 2
    kept.write_bytes(kept.read_bytes()[:-40])  # cut off by a crash
    assert setup.run() == 0
    assert setup.out == expected


HOSTILE = [
    '", "filter", null, []]\n["',
    '\r\n["id", "filter", null, []]\r',
    "\u2028[1]\u2029\x85\x0b\x0c\x1c",
    "\ud800\udfff \x00 \\u000a \\n",
    'final-score.json {"commit": "HEAD"} --output=x',
]


def test_hostile_mail_changes_only_its_own_line(tmp_path, monkeypatch, capfd):
    folder = tmp_path / "hostile"
    folder.mkdir()
    corpus = Corpus(folder)
    members = {}
    for number in range(60):
        text = f"SECRET {HOSTILE[number % len(HOSTILE)]}"
        head = f"From: a@example.com\nMessage-ID: <{text}>\nSubject: s{number}\n\n"
        members[str(number)] = (head + f"{text} {number}").encode(
            "utf-8", "surrogatepass"
        )
    corpus.add("good.tar", tar_bytes(members), label="good", source="good")
    corpus.add("spam.tar", tar_bytes({"1": mail("x")}), label="spam", source="spam")
    ids = [message.id for message in corpus.test_set()]
    setup = Setup(tmp_path, monkeypatch, capfd)
    setup.corpus = corpus
    setup.progress = corpus.root / script.PROGRESS

    def failing(raw):
        text = raw.decode(errors="replace")
        if raw.strip()[-1] % 2:  # the number at the end
            raise type(text.replace("\0", ""), (Exception,), {})(text)
        return Decision(Verdict.KEEP, text)

    monkeypatch.setitem(FILTERS, "failing", failing)
    assert setup.run(name="failing") == 0
    first, saved = setup.out, setup.files()
    assert "other" in first
    _, *lines = map(json.loads, saved[1].splitlines())
    assert sorted(line[0] for line in lines) == sorted(ids)
    assert {tuple(line[1:3]) for line in lines} == {("keep", None), (None, "other")}
    assert b"SECRET" not in b"".join(saved)
    assert setup.run(name="failing") == 0
    assert (setup.out, setup.files()) == (first, saved)


# The real program

DRIVER = """
import os, resource, runpy, subprocess, sys, tempfile, threading, warnings
sys.path.insert(0, {copy!r})
from pathlib import Path
from inbox_guard import datasets
from inbox_guard.datasets import DataFile
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
datasets.load_final_test_set_to_score_once.__defaults__ = (
    None, {files!r}, Path({lock!r}))
seen = []
class Leaves:
    def __init__(self, raw):
        self.raw = raw
    def __del__(self):
        raise ValueError(self.raw)
def hostile(raw):
    seen.append(raw)
    text = raw.decode()
{body}
    return Decision(Verdict.UNSURE, text)
FILTERS["hostile"] = hostile
runpy.run_path({script!r}, run_name="__main__")
"""
NOISY = """
    def fail():
        raise RuntimeError(text)
    def print_for_ever():
        while True:
            os.write(2, raw)
            sys.__stdout__.write(text)
    if len(seen) == 1:
        threading.Thread(target=print_for_ever, daemon=True).start()
        subprocess.Popen(["sh", "-c", 'sleep 1; echo "$0"; echo "$0" >&2', text])
    threading.Thread(target=fail).start()
    warnings.warn(text)
    Leaves(raw)
    if len(seen) % 3 == 0:
        try:
            raise ValueError(text)
        except ValueError:
            raise type(text, (Exception,), {})(text)
"""
EXIT = """
    if len(seen) == 5:
        try:
            raise ValueError(text)
        except ValueError:
            raise type(text, (BaseException,), {})(text)
"""
DISK_FULL = """
    if len(seen) == 5:
        size = os.path.getsize(sys.argv[-1] + "/final-score-progress.jsonl")
        resource.setrlimit(resource.RLIMIT_FSIZE, (size + 20, size + 20))
"""


class Program:
    def __init__(self, folder):
        self.folder = folder
        self.corpus = make_corpus(folder)
        self.copy = folder / "copy"
        ignore = shutil.ignore_patterns("__pycache__")
        for name in ("inbox_guard", "scripts"):
            shutil.copytree(ROOT / name, self.copy / name, ignore=ignore)
        git(self.copy, "init", "-q")
        commit(self.copy)
        self.temporary = folder / "temporary"
        self.temporary.mkdir()

    def run(self, body="", **options):
        code = DRIVER.format(
            copy=str(self.copy),
            files=tuple(self.corpus.files),
            lock=str(self.corpus.lock),
            script=str(self.copy / "scripts" / "score_final.py"),
            body=body,
        )
        options = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE} | options
        done = subprocess.run(
            [sys.executable, "-B", "-c", code, "hostile", "--use-the-only-try"]
            + ["--datasets", str(self.corpus.root)],
            text=True,
            cwd=self.folder,
            env=os.environ | {"TMPDIR": str(self.temporary)},
            timeout=60,
            **options,
        )
        shown = (done.stdout or "") + (done.stderr or "")
        for private in ("SECRET", "example.com", "Traceback"):
            assert private not in shown
        assert not list(self.temporary.iterdir())
        for name in (self.copy / script.RECORD, self.corpus.root / script.PROGRESS):
            assert b"SECRET" not in name.read_bytes()
        return done


@pytest.fixture
def program(tmp_path):
    return Program(tmp_path)


def test_a_filter_that_leaves_noise_everywhere_shows_nothing(program):
    done = program.run(NOISY)
    assert done.returncode == 0, done.stderr
    assert "Errors, counted as kept: other " in done.stdout


def test_an_odd_exit_shows_nothing_and_loses_nothing(program):
    done = program.run(EXIT)
    assert done.returncode == 1
    assert done.stderr.splitlines()[-1] == "Failed: other"
    done = program.run()
    assert done.returncode == 0
    assert "Resuming, with 4 emails done" in done.stderr


def test_a_disk_that_fills_up_in_the_middle_of_a_line_loses_nothing(program):
    done = program.run(DISK_FULL)
    assert done.returncode == 1
    assert done.stdout == ""
    done = program.run()
    assert "Resuming, with 4 emails done" in done.stderr
    assert "Errors" not in done.stdout


# The tuning script


def test_the_tuning_script_scores_nothing_from_the_final_set(setup, monkeypatch):
    corpus, seen = setup.corpus, []
    made_up = (None, corpus.files, corpus.lock, None)
    monkeypatch.setattr(datasets.load_tuning, "__defaults__", made_up)

    def spy(raw):
        seen.append(raw)
        return Decision(Verdict.KEEP, "")

    monkeypatch.setitem(FILTERS, "spy", spy)
    assert tuning_script.main(["spy", "--datasets", str(corpus.root)]) == 0
    assert len(seen) == len(corpus.tuning()) > 0
    assert not set(seen) & {message.raw for message in setup.messages}
    assert setup.loads == 0
    assert setup.files() == [b"", b""]
