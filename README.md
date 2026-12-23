# Inbox guard

Filters unwanted email out of a Gmail inbox in the background, with a chat to control it.

## Status

Work in progress. Only the first step of the filter exists, and nothing here connects to a mailbox. What works now:

- The decision type: keep, filter or unsure. Only a clear "filter" would move an email out of the inbox.
- Downloading public email datasets, checking them, and splitting them into a tuning set and a final test set.
- Scoring a filter on the tuning set.
- The first step of the filter: your block list, your keep list and the people you have written to. An email that names a
  blocked address as its sender is filtered, even if the sender is forged, and in most odd spellings. One from a trusted
  sender is kept only if Gmail's own sender check (DMARC) passed, so a forged one gets no special treatment. **Don't rely on that
  keep rule yet:** how Gmail writes the check hasn't been verified on real mail. That is part of phase 3.

The lists are empty for now, because there is no storage or chat to fill them. The two filters that can be scored are
`keep-everything`, a baseline, and `lists`. Neither filters anything on the public email.

Next are header signals and the local model.

## Setup

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```
uv sync
```

## Commands

| Command | What it does |
|---|---|
| `uv run pytest` | Runs the tests |
| `uv run ruff check && uv run ruff format --check` | Checks the code |
| `uv run python scripts/get_datasets.py` | Downloads the datasets (about 150 MB) and prints counts |
| `uv run python scripts/score.py keep-everything` | Scores the named filter on the tuning set. `--help` lists the filters and options |

The download needs `bsdtar`. macOS includes it. On Ubuntu, install the `libarchive-tools` package. The datasets are real
people's email: they stay in `datasets/`, which Git ignores. Read [Datasets](docs/DATASETS.md) before downloading them.

## Docs

- [Plan](docs/PLAN.md): the phases, and when each is done
- [Architecture](docs/ARCHITECTURE.md): how it decides, and the safety requirements
- [Datasets](docs/DATASETS.md): the public email it is tested on, and its limits
- [Agents](docs/AGENTS.md): who does what, and how work gets merged
- [Decisions](docs/DECISIONS.md): what was chosen, and why
- [Results](docs/RESULTS.md): how well the filter scores, and what the numbers mean
