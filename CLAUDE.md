# Inbox guard

Filters unwanted email out of a personal Gmail inbox in the background. A local web chat controls it.

Read `docs/PLAN.md` for the phases and what is open, `docs/ARCHITECTURE.md` for the design, and `docs/AGENTS.md` for how the agents work together.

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
- Don't tune on the final test set. It is scored once, at the end of phase 2.
- Report scores as they come out, including bad ones.

## Commands

| Command | What it does |
|---|---|
| `uv run pytest` | Runs the tests |
| `uv run ruff check && uv run ruff format --check` | Checks the code |
| `scripts/merge_to_develop.sh <number>` | Merges a pull request into `develop`, if its tests passed |
