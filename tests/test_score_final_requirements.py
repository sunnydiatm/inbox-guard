"""Tests scripts/score_final.py from its requirements, apart from the builder's tests.

Everything is made up: the mail, the datasets folder, the Git repo and the model, which
is a small web server on a free port. Programs that are started run from a copy of the
code with its own list of files, so they can't reach the real final test set.
"""

import json
import os
import re
import resource
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from inbox_guard import datasets, local_model
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
from scripts import score as tuning_script
from scripts import score_final as script
from tests.test_datasets import Corpus, tar_bytes

ROOT = Path(__file__).resolve().parent.parent
CONFIRM = "--use-the-only-try"
PRIVATE = "PRIVATEMARK"
WORDS = [a + b for a in "abcdef" for b in "ghijk"]
TEXT = f"{PRIVATE} made-up words, enough of them for the model to have some text"


def git(folder, *arguments):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    done = subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", *arguments],
        cwd=folder,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def commit_all(folder, message="made up"):
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", message)


def odd_mails(label):
    """Mail that is hard to read: missing headers, odd encodings, empty bodies."""
    sender = f"From: {PRIVATE}-{label}@example.com\n".encode()
    text = f"{TEXT} {label}".encode()
    for number, word in enumerate(("oak", "elm", "ash", "fir", "yew", "box")):
        tag = f"{label} {word}".encode()
        subject = b"Subject: " + PRIVATE.encode() + b" odd " + tag
        kind = b"Content-Type: text/plain; charset="
        fails = b"Content-Type: text/plain; charset*=x\0'a'b"  # in Python's parser
        yield f"empty{number}", sender + subject + b" empty\n\n"
        yield f"nosubject{number}", sender + b"\n" + text + b" nosubject " + tag
        yield f"nosender{number}", subject + b" nosender\n\n" + text + tag
        yield (
            f"charset{number}",
            sender + subject + b" charset\n" + kind + b"no-such\n\n" + text + tag,
        )
        yield (
            f"null{number}",
            sender + subject + b" null\n" + fails + b"\n\n" + text + tag,
        )
        yield f"bytes{number}", sender + subject + b" \xff\xfe\n\n\xff\x00\x80" + tag


def make_corpus(folder, lock=None):
    corpus = Corpus(folder)
    corpus.lock = lock or corpus.lock
    for label in ("good", "spam"):
        members = {
            word: (
                f"From: {PRIVATE}@example.com\nSubject: {PRIVATE} {label} {word}\n\n"
                f"{TEXT} {label} {word}\n"
            ).encode()
            for word in WORDS
        }
        members |= dict(odd_mails(label))
        # Two sources for each label, so that sampling has to work per source.
        names = sorted(members)
        for part in (0, 1):
            chosen = {name: members[name] for name in names[part::2]}
            source = f"{label}{part}"
            corpus.add(f"{source}.tar", tar_bytes(chosen), label=label, source=source)
    return corpus


class FakeOllama:
    """Answers like Ollama on a free port. `mode` is how the chat goes wrong."""

    def __init__(self):
        self.mode = "fine"
        self.digest = local_model.DIGEST
        self.asked = []
        self.fail_after = None  # the number of questions that go well first
        self.fail_mode = "error"
        self.failed = False  # whether an email has met that failure
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, data, status=200):
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                models = [{"name": local_model.MODEL, "digest": fake.digest}]
                self.reply(json.dumps({"models": models}).encode())

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                question = json.loads(body)["messages"][1]["content"]
                made_up = script.MADE_UP_EMAIL in question  # not one of the emails
                mode = fake.mode
                # An outage starts with an email. The made-up one fails after that.
                late = (
                    fake.fail_after is not None and len(fake.asked) >= fake.fail_after
                )
                fake.failed = late and (fake.failed or not made_up)
                if fake.failed:
                    mode = fake.fail_mode
                if mode == "slow":
                    time.sleep(0.6)
                    return
                if mode == "error":
                    self.reply(PRIVATE.encode(), 500)
                elif mode == "nonsense":
                    self.reply(b"<html>" + body)
                elif mode == "no numbers":
                    self.reply(json.dumps({"message": {"content": "B"}}).encode())
                elif mode == "cut":
                    self.send_response(200)
                    self.send_header("Content-Length", "1000")
                    self.end_headers()
                    self.wfile.write(b'{"logprobs"')
                else:
                    if not made_up:
                        fake.asked.append(question)
                    self.reply(json.dumps(fake.answer(question)).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def answer(question):
        likely, other = ("B", "A") if "spam" in question else ("A", "B")
        if re.search("(good|spam) a[a-z]", question):
            likely = "Perhaps"  # an unclear answer
        numbers = [{"token": likely, "logprob": -0.1}, {"token": other, "logprob": -5}]
        return {"logprobs": [{"token": likely, "top_logprobs": numbers}]}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Final:
    """The script in this process, with a made-up repo, datasets folder and model."""

    def __init__(self, folder, monkeypatch, capfd, ollama):
        self.capfd, self.ollama = capfd, ollama
        self.repo = folder / "repo"
        self.repo.mkdir()
        self.corpus = make_corpus(folder, self.repo / "datasets.lock.json")
        self.messages = self.corpus.test_set()
        (self.repo / "code.py").write_text("one = 1\n")
        git(self.repo, "init", "-q", "-b", "main")
        commit_all(self.repo)
        self.record = self.repo / script.RECORD
        self.progress = self.corpus.root / script.PROGRESS
        self.loads = 0
        load = datasets.load_final_test_set_to_score_once

        def load_made_up(root):
            self.loads += 1
            return load(root, self.corpus.files, self.corpus.lock)

        monkeypatch.setattr(datasets, "load_final_test_set_to_score_once", load_made_up)
        monkeypatch.setattr(datasets, "REPO", self.repo)
        monkeypatch.setattr(local_model, "PORT", ollama.port)
        monkeypatch.setattr(local_model, "THRESHOLD", 1.0)

    def main(self, name, *extra, folder=None):
        root = str(folder or self.corpus.root)
        return script.main([name, CONFIRM, "--datasets", root, *extra])

    def run(self, *extra, name="model", folder=None):
        code = self.main(name, *extra, folder=folder)
        self.out, self.err = self.capfd.readouterr()
        shown = self.out + self.err
        for private in (PRIVATE, "example.com", *(m.id for m in self.messages)):
            assert private not in shown
        return code

    def outcomes(self):
        """The saved lines after the first, which describes the run."""
        return [json.loads(x) for x in self.progress.read_text().splitlines()[1:]]

    def reset(self):
        """As if never used. This is only possible because everything is made up."""
        self.record.unlink(missing_ok=True)
        self.progress.unlink(missing_ok=True)
        self.ollama.asked.clear()
        self.ollama.fail_after = None

    def assert_unused(self):
        """Nothing of a try is left, and a real one still works."""
        assert not self.record.exists()
        assert self.progress.read_bytes() == b"" if self.progress.exists() else True
        assert self.ollama.asked == []


@pytest.fixture
def ollama():
    fake = FakeOllama()
    yield fake
    fake.close()


@pytest.fixture
def final(tmp_path, monkeypatch, capfd, ollama):
    return Final(tmp_path, monkeypatch, capfd, ollama)


@contextmanager
def no_file_longer_than(size):
    """A real "can't write" error from the system, like the one of a full disk."""
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


# 1. The right set, the same report, and only from this script


@pytest.mark.parametrize("name", ["model", "headers", "lists+headers+model"])
def test_the_report_is_that_of_the_scorer_on_exactly_the_final_set(final, name):
    assert final.run(name=name) == 0
    direct = tuning_script.score(final.messages, FILTERS[name])
    first, rest = final.out.split("\nRun: ")
    lines = tuning_script.report(direct, "X", name).replace(
        "Split: X", "Split: FINAL TEST SET, scored once"
    )
    assert first == lines
    assert git(final.repo, "rev-parse", "HEAD")[:7] in rest
    ids = {line[0] for line in final.outcomes()}
    assert ids == {message.id for message in final.messages}
    assert not ids & {message.id for message in final.corpus.tuning()}


def test_the_tuning_script_never_loads_the_final_set(final, monkeypatch, capfd):
    load = datasets.load_tuning
    monkeypatch.setattr(
        datasets,
        "load_tuning",
        lambda root: load(root, final.corpus.files, final.corpus.lock),
    )
    root = str(final.corpus.root)
    assert tuning_script.main(["headers", "--datasets", root]) == 0
    assert "final" not in capfd.readouterr().out.lower()
    for extra in ([CONFIRM], ["--split", "test"], ["--final"]):
        with pytest.raises(SystemExit) as stopped:
            tuning_script.main(["headers", "--datasets", root, *extra])
        assert stopped.value.code == 2
    assert final.loads == 0
    final.assert_unused()


# 2. Refusals that must not use up the try


def test_no_refusal_uses_up_the_try(final, monkeypatch, capfd, ollama):
    head = git(final.repo, "rev-parse", "HEAD")
    code = final.repo / "code.py"

    with pytest.raises(SystemExit):
        script.main(["model", "--datasets", str(final.corpus.root)])
    capfd.readouterr()
    final.assert_unused()

    for name in ("nope", "", "MODEL"):
        assert final.run(name=name) == 1
        assert final.err.startswith("Refused: ")
        final.assert_unused()

    code.write_text("two = 2\n")  # changed
    assert final.run() == 1
    assert "uncommitted" in final.err
    git(final.repo, "add", "code.py")  # staged
    assert final.run() == 1
    assert "uncommitted" in final.err
    git(final.repo, "reset", "-q", "--hard")
    code.unlink()  # deleted
    assert final.run() == 1
    assert "uncommitted" in final.err
    git(final.repo, "reset", "-q", "--hard")
    (final.repo / "folder").mkdir()
    (final.repo / "folder" / "new.py").write_text("")  # new, in a new folder
    assert final.run() == 1
    assert "uncommitted" in final.err
    shutil.rmtree(final.repo / "folder")
    final.assert_unused()

    with monkeypatch.context() as patch:
        patch.setattr(local_model, "THRESHOLD", float("inf"))
        assert final.run() == 1
        assert "threshold" in final.err
        final.assert_unused()

    with monkeypatch.context() as patch:
        patch.setattr(local_model, "PORT", 1)  # nothing listens there
        assert final.run() == 1
        assert final.err.startswith("Refused: ")
        final.assert_unused()

    ollama.digest = "f" * 64
    assert final.run() == 1
    assert "another version" in final.err
    final.assert_unused()
    ollama.digest = local_model.DIGEST

    assert git(final.repo, "rev-parse", "HEAD") == head
    assert final.run() == 0


def test_the_threshold_in_the_code_today_is_refused(final, monkeypatch):
    """Until the threshold is measured, the real one is infinite."""
    source = (ROOT / "inbox_guard" / "local_model.py").read_text()
    if 'THRESHOLD = float("inf")' not in source:
        pytest.skip("the threshold has been measured")
    monkeypatch.setattr(local_model, "THRESHOLD", float("inf"))
    assert final.run(name="lists+headers+model") == 1
    assert final.loads == 0


def test_a_model_that_is_listed_but_cannot_answer_can_still_be_repaired(final, ollama):
    """It gets past the first check. The same command has to work later."""
    ollama.mode = "error"
    assert final.run() == 1
    assert final.out == ""
    assert final.outcomes() == []
    ollama.mode = "fine"
    assert final.run() == 0
    assert "Errors" not in final.out or "UnreadableEmail" in final.out


# 3. The record


def test_the_record_is_on_disk_before_any_email_reaches_the_filter(final, monkeypatch):
    seen = []

    def look(raw):
        seen.append((final.record.read_text(), git(final.repo, "status", "-s")))
        return Decision(Verdict.KEEP, raw.decode("latin-1"))

    monkeypatch.setitem(FILTERS, "look", look)
    assert final.run(name="look") == 0
    text, status = seen[0]
    assert set(json.loads(text)) == {
        "date",
        "commit",
        "filter",
        "spam_at_most",
        "model",
        "ollama",
        "python",
    }
    assert status == f"?? {script.RECORD}"  # Git shows it, so it gets committed
    assert PRIVATE not in text


@pytest.mark.parametrize("finished", [True, False])
@pytest.mark.parametrize("state", ["there", "committed", "deleted", "removed in git"])
def test_a_later_run_is_refused(final, ollama, state, finished):
    ollama.fail_after = None if finished else 6
    final.run()
    ollama.fail_after = None
    if state in ("committed", "removed in git"):
        commit_all(final.repo)
    if state == "deleted":
        final.record.unlink()
    if state == "removed in git":
        git(final.repo, "rm", "-q", script.RECORD)
        commit_all(final.repo)
    asked = len(ollama.asked)
    # Another filter, and the same one with another option.
    for extra, name in (((), "headers"), (("--spam-at-most", "2"), "model")):
        assert final.run(*extra, name=name) == 1
        assert final.out == ""
        assert "already used" in final.err
    if state == "removed in git":
        final.progress.unlink()
        assert final.run() == 1
        assert "already used" in final.err
    assert len(ollama.asked) == asked


def test_a_record_that_another_worktree_committed_counts(final, tmp_path, monkeypatch):
    other = tmp_path / "other"
    git(final.repo, "worktree", "add", "-q", "--detach", str(other))
    (other / script.RECORD).write_text("{}")
    commit_all(other)
    assert final.run() == 1
    assert "already used" in final.err
    assert final.loads == 0


# 4. Interrupted runs


@pytest.mark.parametrize("extra", [(), ("--spam-at-most", "3")])
def test_stopping_after_every_single_email_changes_nothing(final, ollama, extra):
    assert final.run(*extra) == 0
    expected, order = final.out, list(ollama.asked)
    assert "unclear answer" in expected
    if extra:
        assert "**This is a sample** of the spam" in expected
    final.reset()
    for number in range(len(order)):
        ollama.fail_after = number
        assert final.run(*extra) == 1
        assert final.out == ""
        assert all(line[2] != "ModelError" for line in final.outcomes())
        if number == 3:
            commit_all(final.repo, "Record the final run")
    ollama.fail_after = None
    assert final.run(*extra) == 0
    assert final.out == expected
    assert ollama.asked == order  # nothing twice, and in the same order


@pytest.mark.parametrize("mode", ["error", "slow", "nonsense", "no numbers", "cut"])
def test_no_kind_of_outage_is_saved(final, ollama, monkeypatch, mode):
    monkeypatch.setattr(local_model, "TIMEOUT_SECONDS", 0.3)
    assert final.run() == 0
    expected = final.out
    final.reset()
    ollama.fail_after, ollama.fail_mode = 5, mode
    assert final.run() == 1
    assert final.out == ""
    assert "Stopped: the local model can't be used" in final.err
    errors = {line[2] for line in final.outcomes()} - {None}
    assert errors <= {"UnreadableEmail"}  # that is about the email itself
    ollama.fail_after = None
    assert final.run() == 0
    assert final.out == expected


def test_a_model_that_is_updated_during_the_run_stops_it(final, ollama, monkeypatch):
    assert final.run() == 0
    expected = final.out
    final.reset()
    answer = ollama.answer

    def update_after_five(question):
        if len(ollama.asked) == 5:
            ollama.digest = "e" * 64
        return answer(question)

    ollama.answer = update_after_five
    assert final.run() == 1
    assert len(ollama.asked) == 5
    assert final.run() == 1  # still another version
    assert final.err.startswith("Refused: ")
    ollama.answer, ollama.digest = answer, local_model.DIGEST
    assert final.run() == 0
    assert final.out == expected


def test_only_the_same_run_resumes(final, ollama, monkeypatch, tmp_path):
    ollama.fail_after = 6
    assert final.run() == 1
    ollama.fail_after = None
    asked, saved = len(ollama.asked), final.progress.read_bytes()

    def refused():
        assert final.run() == 1
        assert final.out == ""
        assert len(ollama.asked) == asked
        assert final.progress.read_bytes() == saved

    # Another commit
    (final.repo / "code.py").write_text("two = 2\n")
    refused()
    commit_all(final.repo)
    refused()
    git(final.repo, "reset", "-q", "--hard", "HEAD~1")
    final.record.write_text(json.dumps(json.loads(saved.splitlines()[0]), indent=2))

    # Another model version
    with monkeypatch.context() as patch:
        patch.setattr(local_model, "DIGEST", "d" * 64)
        refused()

    # Another threshold needs another commit. An infinite one is caught here.
    with monkeypatch.context() as patch:
        patch.setattr(local_model, "THRESHOLD", float("inf"))
        refused()

    # A datasets folder without the progress, and one with another run's
    other = tmp_path / "copy"
    shutil.copytree(final.corpus.root, other)
    (other / script.PROGRESS).unlink()
    assert final.run(folder=other) == 1
    first, *rest = saved.splitlines(keepends=True)
    changed = json.loads(first) | {"commit": "0" * 40}
    (other / script.PROGRESS).write_bytes(
        json.dumps(changed).encode() + b"\n" + b"".join(rest)
    )
    assert final.run(folder=other) == 1
    assert len(ollama.asked) == asked

    assert final.run() == 0


def test_changed_datasets_cannot_resume(final, ollama):
    ollama.fail_after = 6
    assert final.run() == 1
    ollama.fail_after = None
    asked = len(ollama.asked)
    path = final.corpus.root / "good0.tar"
    data = path.read_bytes()
    more = tar_bytes({"x": b"From: x@example.com\nSubject: x\n\nx"})
    path.write_bytes(more)
    assert final.run() == 1
    assert "good0.tar does not match" in final.err
    pins = json.loads(final.corpus.lock.read_text())
    lock = final.corpus.lock.read_text()
    pins["good0.tar"] = datasets.sha256_of(path)
    final.corpus.lock.write_text(json.dumps(pins))  # the lock file is in the repo
    assert final.run() == 1
    assert "has changed" in final.err
    assert len(ollama.asked) == asked
    path.write_bytes(data)
    final.corpus.lock.write_text(lock)
    assert final.run() == 0


@pytest.mark.parametrize("cut", [1, 2, 9, 40, "all but one"])
def test_a_line_that_was_cut_anywhere_is_scored_again(final, ollama, cut):
    assert final.run() == 0
    expected, data = final.out, final.progress.read_bytes()
    last = data.splitlines(keepends=True)[-1]
    drop = len(last) - 1 if cut == "all but one" else cut
    final.progress.write_bytes(data[:-drop])
    assert final.run() == 0
    assert final.out == expected
    assert final.progress.read_bytes() == data


def test_a_full_disk_while_saving_stops_with_advice_and_resumes(
    final, ollama, monkeypatch
):
    assert final.run() == 0
    expected = final.out
    final.reset()
    save, saves = script.Progress.save, []
    limit = no_file_longer_than(0)

    def save_until_full(self, *arguments):
        saves.append(1)
        if len(saves) == 20:
            nonlocal limit
            limit = no_file_longer_than(final.progress.stat().st_size + 10)
            limit.__enter__()
        save(self, *arguments)

    with monkeypatch.context() as patch:
        patch.setattr(script.Progress, "save", save_until_full)
        try:
            code = final.main("model")
        finally:
            limit.__exit__(None, None, None)
    out, err = final.capfd.readouterr()
    assert (code, out) == (1, "")
    assert final.run() == 0
    assert final.out == expected
    assert "disk" in err.splitlines()[-1], err


def test_a_full_disk_while_recording_does_not_lose_the_try(final, monkeypatch):
    """No email was scored yet, so the same command has to work once there is room."""
    write = script.write_record

    def write_when_full(run):
        with no_file_longer_than(20):
            write(run)

    with monkeypatch.context() as patch:
        patch.setattr(script, "write_record", write_when_full)
        assert final.run() == 1
    assert final.outcomes() == []
    assert final.run() == 0, final.err


def test_a_full_disk_while_starting_does_not_lose_the_try(final, monkeypatch):
    start = script.Progress.start

    def start_when_full(self, run):
        with no_file_longer_than(20):
            start(self, run)

    with monkeypatch.context() as patch:
        patch.setattr(script.Progress, "start", start_when_full)
        final.main("model")
    final.capfd.readouterr()
    assert not final.record.exists()
    assert final.run() == 0, final.err


def test_an_unreadable_email_is_an_error_with_the_same_report_later(final, ollama):
    """The mail with a null byte in its charset. It is not an outage."""
    assert final.run() == 0
    expected = final.out
    assert "UnreadableEmail" in expected
    assert final.run() == 0
    assert final.out == expected


# The real program, from a copy


DRIVER = """
import json, os, runpy, signal, sys, time
settings = json.loads(sys.argv.pop(1))
sys.path.insert(0, settings["copy"])
from pathlib import Path
from inbox_guard import datasets
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
from scripts import score as tuning_script
files = tuple(datasets.DataFile(**file) for file in settings["files"])
datasets.load_final_test_set_to_score_once.__defaults__ = (
    None, files, Path(settings["lock"]))
tuning_script.PROGRESS_SECONDS = settings.get("progress_seconds", 10)

def steady(raw):
    with open(settings["calls"], "ab", buffering=0) as file:
        file.write(b"x")
    print(raw, flush=True)
    time.sleep(settings.get("pause", 0))
    verdict = Verdict.FILTER if b"spam" in raw else Verdict.KEEP
    return Decision(verdict, raw.decode("latin-1"))

FILTERS["steady"] = FILTERS["other"] = steady

def die_at(module, name, number):
    # Ends the process as SIGKILL does, just before one call of a function.
    real, calls = getattr(module, name), []
    def wrapped(*arguments, **options):
        calls.append(1)
        if len(calls) == number:
            os.kill(os.getpid(), signal.SIGKILL)
        return real(*arguments, **options)
    setattr(module, name, wrapped)

if "die" in settings:
    name, number = settings["die"]
    die_at({"fsync": os, "dumps": json}[name], name, number)
runpy.run_path(settings["copy"] + "/scripts/score_final.py", run_name="__main__")
"""


class Program:
    def __init__(self, folder):
        self.folder = folder
        self.corpus = make_corpus(folder)
        self.messages = self.corpus.test_set()
        self.copy = folder / "copy"
        for name in ("inbox_guard", "scripts"):
            ignore = shutil.ignore_patterns("__pycache__")
            shutil.copytree(ROOT / name, self.copy / name, ignore=ignore)
        git(self.copy, "init", "-q")
        commit_all(self.copy)
        self.calls = folder / "calls"
        self.record = self.copy / script.RECORD
        self.progress = self.corpus.root / script.PROGRESS

    def start(self, name="steady", extra=(), **settings):
        settings |= {
            "copy": str(self.copy),
            "files": [vars(file) for file in self.corpus.files],
            "lock": str(self.corpus.lock),
            "calls": str(self.calls),
        }
        command = [sys.executable, "-B", "-c", DRIVER, json.dumps(settings), name]
        command += [CONFIRM, "--datasets", str(self.corpus.root), *extra]
        return subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=self.folder,
        )

    def finish(self, process):
        out, err = process.communicate(timeout=60)
        for private in (PRIVATE, "example.com", "Traceback", self.messages[0].id):
            assert private not in out + err
        return process.returncode, out, err

    def run(self, **settings):
        return self.finish(self.start(**settings))

    def reset(self):
        for path in (self.record, self.progress, self.calls):
            path.unlink(missing_ok=True)


@pytest.fixture
def program(tmp_path):
    return Program(tmp_path)


# In this order: the progress file's first line, its folder, the record, its folder, and
# then one for each email. "dumps" comes before each line is written.
@pytest.mark.parametrize(
    "point",
    [("fsync", n) for n in (1, 2, 3, 4, 5, 12)] + [("dumps", n) for n in (1, 2, 3, 9)],
    ids=lambda point: f"{point[0]}{point[1]}",
)
def test_being_killed_at_any_point_loses_nothing(program, point):
    code, expected, err = program.run()
    assert code == 0, err
    program.reset()
    assert program.run(die=point)[0] == -9
    code, out, err = program.run()
    assert code == 0, err
    assert out == expected


def test_a_screen_that_went_away_does_not_change_the_report(program):
    """Progress is told inside the scored part, so a failure there can look like an
    email's error. It may stop the run, but a report has to be the right one."""
    code, expected, err = program.run()
    assert code == 0, err
    program.reset()
    process = program.start(progress_seconds=0, pause=0.02)
    for line in process.stderr:
        if "only try has started" in line:
            break
    process.stderr.close()
    out = process.stdout.read()
    process.stdout.close()
    process.wait(timeout=60)
    assert program.run()[1] == expected  # a later run repairs it
    assert out in ("", expected)


# 5. Two runs at the same time


@pytest.mark.parametrize("names", [("steady", "steady"), ("steady", "other")])
def test_two_programs_started_together_score_once(program, names):
    for _ in range(3):
        program.reset()
        running = [program.start(name=name, pause=0.01) for name in names]
        results = [program.finish(process) for process in running]
        assert sorted(code for code, _, _ in results) == [0, 1], results
        assert program.calls.stat().st_size == len(program.messages)
        header, *lines = map(json.loads, program.progress.read_text().splitlines())
        assert header == json.loads(program.record.read_text())
        assert sorted(line[0] for line in lines) == sorted(
            message.id for message in program.messages
        )


def test_two_programs_resuming_together_score_once(program):
    expected = program.run()[1]
    program.reset()
    assert program.run(die=("fsync", 10))[0] == -9
    done = len(program.progress.read_text().splitlines()) - 1
    program.calls.unlink()
    running = [program.start(pause=0.02) for _ in range(2)]
    results = [program.finish(process) for process in running]
    assert sorted(code for code, _, _ in results) == [0, 1], results
    assert expected in [out for _, out, _ in results]
    assert program.calls.stat().st_size == len(program.messages) - done


def test_a_run_that_checked_the_record_too_early_leaves_the_other_one_alone(
    final, monkeypatch
):
    """The second run looks for a record and finds none. Then the first one tries to
    start, but it can't, as the second one had the lock before it looked."""
    real, codes = script.identify_run, []

    def first_run_gets_in_between(*arguments):
        found = real(*arguments)
        monkeypatch.setattr(script, "identify_run", real)
        codes.append(final.main("model"))
        assert final.loads == 0
        assert not final.record.exists()
        return found

    monkeypatch.setattr(script, "identify_run", first_run_gets_in_between)
    assert final.run(name="headers") == 0, final.err
    assert codes == [1]
    assert json.loads(final.record.read_text())["filter"] == "headers"
    header = json.loads(final.progress.read_text().splitlines()[0])
    assert header["filter"] == "headers"
    assert final.run(name="model") == 1
    assert "already used" in final.err


# 6. Nothing from an email gets out


def test_hostile_errors_reach_neither_the_screen_nor_the_files(final, monkeypatch):
    def hostile(raw):
        text = raw.decode("latin-1")
        print(text)
        print(text, file=sys.stderr)
        os.write(2, raw)
        if len(raw) % 3 == 0:
            try:
                raise KeyError(text)
            except KeyError as error:
                raise ValueError(text) from error
        if len(raw) % 3 == 1:
            raise type(f"{PRIVATE} {text[:20]}".replace("\0", ""), (Exception,), {})
        return Decision(Verdict.UNSURE, text)

    monkeypatch.setitem(FILTERS, "hostile", hostile)
    assert final.run(name="hostile") == 0  # run() checks the screen
    assert "Errors, counted as kept" in final.out
    files = final.record.read_text() + final.progress.read_text()
    assert PRIVATE not in files
    assert "example.com" not in files
    for message_id, verdict, error, model in final.outcomes():
        assert re.fullmatch("[0-9a-f]{64}", message_id)
        assert verdict in (None, "unsure")
        assert error in (None, "ValueError", "other")
        assert model == []


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit, MemoryError])
def test_a_sudden_stop_shows_no_email(final, monkeypatch, stop):
    def stopping(raw):
        raise stop(raw.decode("latin-1"))

    monkeypatch.setitem(FILTERS, "stopping", stopping)
    final.run(name="stopping")  # run() checks the screen
    assert PRIVATE not in final.progress.read_text()
