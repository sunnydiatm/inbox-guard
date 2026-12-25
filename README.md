# Inbox guard

Filters unwanted email out of a Gmail inbox in the background, with a chat to control it.

## Status

Work in progress. The filter has its three steps, and nothing here connects to a real mailbox. What works now:

- The decision type: keep, filter or unsure. Only a clear "filter" would move an email out of the inbox.
- Downloading public email datasets, checking them, and splitting them into a tuning set and a final test set.
- Scoring a filter on the tuning set.
- The first step of the filter: your block list, your keep list and the people you have written to. An email that names a
  blocked address as its sender is filtered, even if the sender is forged, and in most odd spellings. One from a trusted
  sender is kept only if Gmail's own sender check (DMARC) passed, so a forged one gets no special treatment. **Don't rely on that
  keep rule yet:** how Gmail writes the check hasn't been verified on real mail. That is part of phase 3.
- The second step: header signals. It filters an email whose subject or sender name is disguised, with hidden characters
  inside words or with Cyrillic or Greek letters posing as Latin ones. **It catches very little:** 17 of 20,511 spam emails
  on the tuning set, and none of the 3,795 good ones. Signals that caught more could also hide wanted mail, so they were left out.
  Replies are skipped: this step has no opinion on an email with an `In-Reply-To` or `References` header.
- The third step: a local model in Ollama. It filters an email if the model finds junk at least about 4.5 times as likely as wanted. Replies
  are skipped here too. If Ollama is off when a filter is scored, the score isn't valid.

- Moving filtered email out of the inbox, and undoing that, **against a fake mailbox in the tests only**. Decisions, your lists and the
  undo history are kept in a database on your computer, without email text. Watch-only is the default: it records decisions and
  moves nothing. There is no command yet to start the guard, or to switch moving on.

**On the final test set, all three steps together filtered 2 of 3,315 good emails**, which passes the target of at most 1 in 200. They caught
about 1 in 7 recent spam emails, and 42% of the spam from 2002. Read the [limits](docs/RESULTS.md#what-the-final-score-means) before relying on it:

- The model judged only 1,488 of those good emails. Almost all of the others were replies.
- The test mail has no recent newsletters, receipts or personal mail.
- Hostile text in an email can talk the model out of filtering, and in a few tries it got a wanted email filtered.

The lists are empty for now, because there is no chat to fill them. The filters that can be scored are
`keep-everything` (a baseline), `lists`, `headers`, `lists+headers`, `model` and `lists+headers+model`. The first two filter nothing
on the public email. The last two need Ollama.

## Setup

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```
uv sync
```

The model step also needs [Ollama](https://ollama.com/), running on the same computer, and this model (2 GB):

```
ollama pull llama3.2
```

The code accepts only the exact version that was measured. If Ollama ever offers a newer one, the filter says so and doesn't use it.

## Commands

| Command | What it does |
|---|---|
| `uv run pytest` | Runs the tests |
| `uv run ruff check && uv run ruff format --check` | Checks the code |
| `uv run python scripts/get_datasets.py` | Downloads the datasets (about 150 MB) and prints counts |
| `uv run python scripts/score.py keep-everything` | Scores the named filter on the tuning set. `--help` lists the filters and options |
| `caffeinate -i uv run python scripts/score_final.py <filter> --use-the-only-try` | Scores the finished filter on the final test set. **This works once, ever, and has been used.** See below |
| `uv run python scripts/try_hostile_emails.py` | Sends made-up hostile emails to the real model and shows how far they move its confidence. Needs Ollama |

**The final run** was done on December 24, 2026, and the script now refuses another. This is how it was meant to be used: start it from a commit with no uncommitted changes. As soon as it says that the only try has started, commit
`final-score.json`, alone. Change nothing else in the repo, and don't update Ollama or Python, until the report is there. If the run
is interrupted, give the same command again, with the same datasets folder, and it goes on where it stopped. `caffeinate` keeps a
Mac awake. The finished report is also kept in the datasets folder, as `final-score-report.json`, but copy it into
`docs/RESULTS.md` right away.

The download needs `bsdtar`. macOS includes it. On Ubuntu, install the `libarchive-tools` package. The datasets are real
people's email: they stay in `datasets/`, which Git ignores. Read [Datasets](docs/DATASETS.md) before downloading them.

## Docs

- [Plan](docs/PLAN.md): the phases, and when each is done
- [Architecture](docs/ARCHITECTURE.md): how it decides, and the safety requirements
- [Datasets](docs/DATASETS.md): the public email it is tested on, and its limits
- [Agents](docs/AGENTS.md): who does what, and how work gets merged
- [Decisions](docs/DECISIONS.md): what was chosen, and why
- [Results](docs/RESULTS.md): how well the filter scores, and what the numbers mean
