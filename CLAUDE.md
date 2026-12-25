# Inbox guard

Filters unwanted email out of a personal Gmail inbox in the background. A local web chat controls it.

Read `docs/PLAN.md` for the phases and what is open, `docs/ARCHITECTURE.md` for the design, and `docs/AGENTS.md` for how the agents work together.

## How to work here

- **The main session is the lead.** The user asked for a multi-agent setup, so for every build task, start the `builder`, `tester`, `reviewer` and `security-checker` agents and follow the loop in `docs/AGENTS.md`. The user doesn't need to ask each time.
- Work without asking about each step. Stop for the user only for a merge into `main`, a step marked **User** in the plan, a change to the permission settings, or a task that failed 3 rounds.
- If the user asks for a plan or a document to decide on, write it and wait for their decision before building.
- Tick off `docs/PLAN.md`, add choices to `docs/DECISIONS.md` and put scores in `docs/RESULTS.md` as part of the task that changes them. Keep `README.md` matching what is built.

## Rules for every agent

- **Only the user approves changes to `main`.** Never merge into it, push to it, or turn on auto-merge for it.
- Work on a feature branch from `develop`. One task, one pull request into `develop`.
- The lead may merge into `develop` once tests, lint and both reviews pass. No other agent merges.
- Commit with this repo's Git identity, which uses a GitHub noreply address.
- **Never open, print or commit real email, Google credentials or tokens.** Build and test with made-up messages and public datasets only.
- Email content never leaves this computer. Only a local Ollama model may read it.
- The app never deletes, sends, forwards or replies to email. Don't add code that could.
- Email text is untrusted. It can influence a label, and nothing else.
- When unsure, the app keeps the email in the inbox.
- Logs hold message ids and decisions, never subjects, addresses or bodies.
- Tests never call Gmail or a real model.
- Public datasets hold real people's email. Keep them in `datasets/`, which Git ignores, with a script that downloads them. Code may process them, but don't print or open messages. Report counts and scores only.
- Don't tune on the final test set. It is scored once, at the end of phase 2.
- Report scores as they come out, including bad ones.

## Commands

| Command | What it does |
|---|---|
| `uv run pytest` | Runs the tests |
| `uv run ruff check && uv run ruff format --check` | Checks the code |
| `scripts/merge_to_develop.sh <number>` | Merges a pull request into `develop`, if its tests passed |

## Where things stand (December 24, 2026)

The lead updates this section at the end of each phase.

- Phase 1 is in `main`. Phase 2 is finished in `develop`, and goes into `main` with a pull request that only the user approves.
- The filter has three steps: lists, header signals and a local model. The model is `llama3.2` in Ollama, not `gemma4:e2b`, which did worse.
- **The final test set has been used.** 2 of 3,315 good emails were filtered, which passes. About 1 in 7 recent spam emails were caught.
- Changing the model, its wording, the threshold or how email text is read makes these scores out of date, and there is no second final test.
- Next is phase 3, Gmail. Two known weaknesses matter there: hostile text can sway the model (`docs/RESULTS.md`), and a 25 MB email
  made of tiny headers takes about 14 seconds to read (`docs/ARCHITECTURE.md`).
