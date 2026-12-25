# Inbox guard

Filters unwanted email out of a Gmail inbox in the background, with a chat to control it.

## Status

Work in progress. The filter has its three steps. The app can sign in to Gmail and read an inbox, and
[watch it](#watch-your-inbox) without moving anything, but this has only been tested against a made-up Google. What works now:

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
- Signing in to Gmail, and a client that reads the inbox. It asks Google for permission to read only, so it can't change anything.
- Moving filtered email out of the inbox, and undoing that, **against a fake mailbox in the tests only**. Decisions, your lists and the
  undo history are kept in a database on your computer, without email text. Watch-only is the default: it records decisions and
  moves nothing. There is no command to switch moving on.
- Watch-only mode for a Gmail inbox: a program that checks new email every few minutes, and shows what it would have filtered.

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

### Gmail

The app needs its own sign-in credentials, which you create at Google for free. Google sometimes renames these menus.

1. Open the [Google Cloud console](https://console.cloud.google.com/), signed in with the Gmail account, and create a project.
2. Under "APIs & Services", open the library, find the **Gmail API** and turn it on.
3. Set up the consent screen (also called "Google Auth Platform"). The app name can be anything, such as "Inbox guard". The support email and
   the contact address are your own. Choose **External** as the audience. When the form is finished, open the **Audience** page and add your
   own address as a **test user**. Leave the app in "Testing".
4. Under "Clients" or "Credentials", create an OAuth client of the type **Desktop app**. **Download its JSON file right then:** Google may not
   show the secret again. If you missed it, create a new client.
5. Move the file to this folder, under this exact name. If Downloads holds several `client_secret_` files, the second command fails: delete
   the old ones first.

   ```
   mkdir -p ~/Library/Application\ Support/inbox-guard
   mv ~/Downloads/client_secret_*.json ~/Library/Application\ Support/inbox-guard/client_secret.json
   ```

6. Run `uv run python scripts/sign_in.py`. Your browser opens. Google warns that it hasn't verified the app, which is expected for your own
   one. Choose "Continue", or "Advanced" and then "Go to" with your app's name. Allow it to read your email.

**Never share the client file, or `token.json`, which the sign-in saves next to it.** Don't put them in this repo or in a chat. With the
token, somebody can read your email.

If Google's page says "Access blocked", your address is probably missing from the test users. Stop the command with Ctrl+C, add the address
on the Audience page and try again.

If Google's page says that the scope is invalid, stop the command with Ctrl+C and run it again with `--with-settings`. That asks for the
wider permission, which also allows reading your Gmail settings, but still no changes. While the app is in "Testing", Google ends the sign-in after 7 days, and you
have to sign in again.

## Watch your inbox

This checks new email and records what it **would** filter. **It moves nothing**: Google allows the app only to read.

**Start:** do the [setup](#setup) above, with Gmail. Open the Ollama app. Then run this in a terminal window, in the folder of this
project, and leave the window open:

```
caffeinate -i uv run python scripts/watch.py
```

It checks every 5 minutes. Only email that arrives after it has said "The first start worked" counts. `caffeinate -i` keeps the Mac awake while it runs, but
closing the lid still puts it to sleep. That is fine: it goes on after the Mac wakes.

**If something is wrong**, it says what to do:

- If it says "Not started", fix the problem and start it again.
- If it was already running, for example when the sign-in expires, leave the window open and fix the problem. It tries again by itself, after
  30 minutes at most.

**Read the summary:** run this in a second window, also while the first one runs. It shows only counts, for each reason and for
each day. That is the day of the decision, which can be later than the day the email arrived.

```
uv run python scripts/watch.py --summary
```

- **would filter:** it would have moved this email out of the inbox. An email that you archived before the check is counted too.
- **after a gap:** it looks unwanted, but would stay. Gmail's history didn't show whether the email is new. That can happen after the Mac was
  off for a week, but also just after the first start.
- **keep** and **unsure:** the email would stay.
- **not checked:** it couldn't be checked, or you deleted it first. The app would leave it alone.

**See which emails it would have filtered:** this also lists those after a gap, and says so. It prints a Gmail link for each,
with the time of the decision and the reason. Open the links in the browser where you are signed in to Gmail. If you use several accounts there, you may have to change the `0` in `/u/0/` to `1` or `2`.
A link may open the whole conversation, or just a list if the email was deleted. Google doesn't document these links, so they may stop
working.

```
uv run python scripts/watch.py --links
```

**Stop:** press Ctrl+C in the first window. Start it again whenever you like, and it goes on from there.

**To use another Gmail account,** stop the program and delete its database before you sign in to that account. **This deletes all decisions
so far:**

```
rm ~/Library/Application\ Support/inbox-guard/inbox-guard.sqlite3*
```

## Commands

| Command | What it does |
|---|---|
| `uv run pytest` | Runs the tests |
| `uv run ruff check && uv run ruff format --check` | Checks the code |
| `uv run python scripts/get_datasets.py` | Downloads the datasets (about 150 MB) and prints counts |
| `uv run python scripts/score.py keep-everything` | Scores the named filter on the tuning set. `--help` lists the filters and options |
| `caffeinate -i uv run python scripts/score_final.py <filter> --use-the-only-try` | Scores the finished filter on the final test set. **This works once, ever, and has been used.** See below |
| `uv run python scripts/try_hostile_emails.py` | Sends made-up hostile emails to the real model and shows how far they move its confidence. Needs Ollama |
| `uv run python scripts/sign_in.py` | Signs in to Gmail, to read email. Needs the [setup](#gmail) above |
| `caffeinate -i uv run python scripts/watch.py` | [Watches the inbox](#watch-your-inbox) until Ctrl+C, and moves nothing. `--once` checks a single time |
| `uv run python scripts/watch.py --summary` | Shows counts of what it decided |
| `uv run python scripts/watch.py --links` | Shows a Gmail link to each email it would have filtered, and to those after a gap |
| `uv run python scripts/sign_in.py --sign-out` | Revokes the access at Google and deletes it from this computer |
| `uv run python scripts/check_sender_header.py` | Counts how Gmail writes its sender check on your newest 200 emails, with spam and trash. Prints only fixed labels and numbers, and saves nothing. `--messages` reads up to 500, and `--test` counts only the [test emails](docs/SENDER_TESTS.md) |
| `uv run python scripts/check_sender_header.py --history` | Checks, by counts only, whether the app's rule for telling new mail from mail that you moved into the inbox fits your mailbox. It ends with a plain answer |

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
- [Test emails](docs/SENDER_TESTS.md): made-up emails that would show how Gmail writes hostile values, for you to approve
- [Results](docs/RESULTS.md): how well the filter scores, and what the numbers mean
