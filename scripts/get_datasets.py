"""Downloads the public email datasets once, checks them, and prints counts only.

Usage: uv run python scripts/get_datasets.py [--pin-new]
"""

import argparse
import http.client
import json
import re
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard import datasets
from inbox_guard.datasets import DataFile, DatasetError

USER_AGENT = "dataset-downloader/1.0"
PAUSE_SECONDS = 3


class _HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        if not url.lower().startswith("https://"):
            raise DatasetError("was redirected away from HTTPS")
        return super().redirect_request(request, response, code, message, headers, url)


def download(file: DataFile, root: Path, pin: str | None = None) -> None:
    """Saves the file only if it matches its pin, or is complete if it has none yet."""
    request = urllib.request.Request(file.url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(_HttpsRedirects)
    part = root / f"{file.name}.part"
    try:
        with opener.open(request, timeout=60) as response, part.open("wb") as out:
            length = response.headers.get("Content-Length")
            chunked = response.headers.get("Transfer-Encoding", "").lower() == "chunked"
            if length is not None and not re.fullmatch("[0-9]+", length):
                raise DatasetError("was sent with a malformed length")
            if length is None and not chunked and not pin:
                raise DatasetError("was sent without a length, so it may be incomplete")
            while chunk := response.read(1 << 20):
                out.write(chunk)
        size = part.stat().st_size
        if not size or (length is not None and int(length) != size):
            raise DatasetError("downloaded incompletely")
        if pin and datasets.sha256_of(part) != pin:
            raise DatasetError("does not match its SHA-256 in the lock file")
        part.replace(root / file.name)
    except DatasetError as error:
        raise DatasetError(f"{file.name} {error}") from None
    except (OSError, http.client.HTTPException, ValueError) as error:
        # The server chooses the rest of the error text, so it is left out.
        reason = (
            f"HTTP {error.code}" if hasattr(error, "code") else type(error).__name__
        )
        raise DatasetError(f"{file.name} could not be downloaded: {reason}") from None
    finally:
        part.unlink(missing_ok=True)


def fetch_all(files, root: Path, lock: Path, pin_new: bool) -> None:
    """A file that is present is never fetched again, even if it fails its check."""
    root.mkdir(exist_ok=True)
    pins = datasets.read_pins(lock)
    for file in files:
        path = root / file.name
        if file.name not in pins and not pin_new:
            raise DatasetError(f"{file.name} has no SHA-256 in the lock file")
        if not path.exists():
            print(f"Downloading {file.name}", flush=True)
            download(file, root, pins.get(file.name))
            time.sleep(PAUSE_SECONDS)
        if file.name not in pins:
            pins[file.name] = datasets.sha256_of(path)
            lock.write_text(json.dumps(pins, indent=2, sort_keys=True) + "\n")
        datasets.check_file(path, pins)


def summarise(files, root: Path, lock: Path) -> None:
    counts = datasets.Counts()
    names: dict[str, Counter] = defaultdict(Counter)
    totals: Counter = Counter()
    for message in datasets.load_tuning(root, files, lock, counts):
        totals[message.source] += 1
        # A malformed name can hold an address, so only plain ones are counted.
        found = {name for name, _ in datasets.headers(message.raw)}
        names[message.source].update(n for n in found if re.fullmatch("[a-z0-9-]+", n))

    row = "{:<20}{:<7}{:<8}{:>9}{:>9}{:>9}".format
    print("\n" + row("source", "label", "era", "tuning", "test", "all"))
    by_label: Counter = Counter()
    for source, label, era in dict.fromkeys(key[:3] for key in counts.kept):
        tuning, test = (counts.kept[source, label, era, s] for s in ("tuning", "test"))
        by_label[label, "tuning"] += tuning
        by_label[label, "test"] += test
        print(row(source, label, era, tuning, test, tuning + test))
    for label in (datasets.GOOD, datasets.SPAM):
        tuning, test = by_label[label, "tuning"], by_label[label, "test"]
        print(row("all", label, "", tuning, test, tuning + test))

    print("\nLargest groups that share a subject or body")
    for label in (datasets.GOOD, datasets.SPAM):
        sizes = sorted(
            (n for (of, _), n in counts.groups.items() if of == label), reverse=True
        )
        print(f"  {label}: {', '.join(map(str, sizes[:5]))} of {sum(sizes)} messages")

    print("\nDropped")
    for (source, reason), number in sorted(counts.skipped.items()):
        print(f"  {source}: {number} skipped, {reason}")
    for source, number in counts.duplicates.items():
        print(f"  {source}: {number} exact duplicates")
    print(f"  {sum(counts.conflicts.values())} with both labels")

    print("\nHeader names that give away a source, as a share of its tuning messages")
    shares = {
        source: {
            name: number / totals[source] for name, number in names[source].items()
        }
        for source in totals
    }
    every_name = sorted(set().union(*shares.values()))
    for source in totals:
        for name in every_name:
            here = shares[source].get(name, 0)
            others = [shares[other].get(name, 0) for other in totals if other != source]
            if here >= 0.9 and sum(share <= 0.1 for share in others) * 2 >= len(others):
                print(f"  {source} has {name}: {_row(shares, name)}")
    print("\nHeaders added by spam or virus filters, in at least 5% of a source")
    for name in every_name:
        if re.search("spam|virus|scan|rspam|junk|phish", name) and any(
            share.get(name, 0) >= 0.05 for share in shares.values()
        ):
            print(f"  {name}: {_row(shares, name)}")


def _row(shares: dict[str, dict[str, float]], name: str) -> str:
    found = {source: share[name] for source, share in shares.items() if name in share}
    return ", ".join(f"{source} {share:.0%}" for source, share in found.items())


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download, check and count the email datasets."
    )
    parser.add_argument(
        "--pin-new",
        action="store_true",
        help="add the SHA-256 of files the lock file lacks",
    )
    pin_new = parser.parse_args().pin_new
    try:
        fetch_all(datasets.FILES, datasets.DATASETS, datasets.LOCK, pin_new)
        summarise(datasets.FILES, datasets.DATASETS, datasets.LOCK)
    except DatasetError as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
