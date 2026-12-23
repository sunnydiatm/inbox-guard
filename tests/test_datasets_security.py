"""Attacks on the dataset download and loader. All data is made up."""

import bz2
import contextlib
import hashlib
import io
import json
import random
import tarfile
import time
import urllib.request
from email.message import Message as Headers

import pytest

from inbox_guard import datasets
from inbox_guard.datasets import DataFile, DatasetError
from scripts import get_datasets

MAIL = b"From: a@example.com\nSubject: made-up secret\n\nSome text\n"


def tar_of(*contents, pax=None):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for number, content in enumerate(contents):
            info = tarfile.TarInfo(str(number))
            info.size = len(content)
            info.pax_headers = pax or {}
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


@pytest.fixture
def load(tmp_path):
    """Pins one file and reads all of its messages through the public loaders."""

    def load(name, kind, data):
        (tmp_path / name).write_bytes(data)
        lock = tmp_path / "lock.json"
        lock.write_text(json.dumps({name: hashlib.sha256(data).hexdigest()}))
        file = DataFile(name, f"https://example.com/{name}", kind, "a", "good", "old")
        return [
            message.raw
            for loader in (
                datasets.load_tuning,
                datasets.load_final_test_set_to_score_once,
            )
            for message in loader(tmp_path, [file], lock)
        ]

    return load


# Hostile archives


def test_a_7z_download_that_is_not_7z_never_reaches_bsdtar(load, tmp_path, monkeypatch):
    # bsdtar detects the format itself. In an mtree file, contents= names any local
    # file, and real bsdtar 3.5.3 returned that file's text as a message. This stand-in
    # does the same, because CI has no bsdtar.
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "out.tar").write_bytes(tar_of(b"X-Local: file\n\nprivate"))
    program = folder / "bsdtar"
    program.write_text(f'#!/bin/sh\n/bin/cat "{folder}/out.tar"\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))
    with pytest.raises(DatasetError):
        load("a.7z", "7z", b"#mtree\n./x type=file contents=/some/local/file\n")


def test_an_archive_error_does_not_quote_a_message(load):
    # The sparse 1.0 marker makes tarfile parse the message's first line as a number.
    sparse = {"GNU.sparse.major": "1", "GNU.sparse.minor": "0"}
    data = bz2.compress(tar_of(b"Subject: made-up secret\n\nx", pax=sparse))
    with pytest.raises(Exception) as caught:
        load("a.tar.bz2", "tar", data)
    assert "secret" not in str(caught.value)
    assert caught.type is DatasetError


def test_a_damaged_header_does_not_silently_drop_the_messages_after_it(load):
    data = bytearray(tar_of(*(MAIL + b"%d" % number for number in range(4))))
    data[1024 + 5] ^= 1  # the second member's header no longer matches its checksum
    with pytest.raises(DatasetError):
        load("a.tar.bz2", "tar", bz2.compress(data))


def test_a_truncated_archive_is_an_error_that_names_the_file(load):
    noise = random.Random(1).randbytes(30_000)
    data = bz2.compress(tar_of(MAIL + noise))
    with pytest.raises(DatasetError, match=r"a\.tar\.bz2"):
        load("a.tar.bz2", "tar", data[: len(data) // 2])


def test_links_and_devices_are_not_followed(load):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as tar:
        for kind in (
            tarfile.SYMTYPE,
            tarfile.LNKTYPE,
            tarfile.CHRTYPE,
            tarfile.FIFOTYPE,
        ):
            info = tarfile.TarInfo("/../../x")
            info.type, info.linkname = kind, "/etc/hosts"
            tar.addfile(info)
    assert load("a.tar.bz2", "tar", buffer.getvalue()) == []


# Hostile messages


def seconds(action):
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


def test_a_file_without_separators_is_not_a_crash(load):
    with contextlib.suppress(DatasetError):
        assert load("a.mbox", "mbox", b"<html>Not found</html>") == []


@pytest.mark.parametrize(
    "attack",
    [
        pytest.param(
            lambda: list(
                datasets.split_mbox(
                    b"From a Jan 1 10:00:00 2026\nA: b\n\nFrom "
                    + b"1 10:00 2026 " * 1000
                    + b"\n\n"
                )
            ),
            id="a 13 KB body line that looks like many separators",
        ),
        pytest.param(
            lambda: datasets.normalised_subject(b"a" * 40_000),
            id="a 40 KB subject without spaces",
        ),
        pytest.param(
            lambda: datasets.normalised_subject(b"=?a?q?" * 12_000),
            id="a 72 KB subject of unfinished encoded words",
        ),
        pytest.param(
            lambda: datasets.headers(b"A: b\n" + b" cccccccc\n" * 100_000),
            id="a 1 MB folded header",
        ),
    ],
)
def test_one_message_cannot_stall_the_loader(attack):
    assert seconds(attack) < 0.4


# Downloads


def test_a_redirect_through_http_is_refused(tmp_path, monkeypatch):
    # Only the last address is checked, so one plain HTTP hop can choose the content.
    contacted = []

    def reply(url, code, location=None):
        response = io.BytesIO(b"chosen by the network")
        response.url, response.code, response.msg = url, code, "x"
        response.status = code
        response.headers = Headers()
        if location:
            response.headers["Location"] = location
        response.info = lambda: response.headers
        return response

    def answer(handler, request):
        url = request.full_url
        contacted.append(url)
        if url == "https://example.com/a":
            return reply(url, 302, "http://example.com/a")
        if url.startswith("http://"):
            return reply(url, 302, "https://attacker.example/a")
        return reply(url, 200)

    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", answer)
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", answer)
    file = DataFile("a", "https://example.com/a", "mbox", "a", "good", "old")
    with pytest.raises(DatasetError):
        get_datasets.download(file, tmp_path)
    assert not [url for url in contacted if url.startswith("http://")]
