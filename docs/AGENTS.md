# The agent team

Defined in `.claude/agents/`. Start Claude Code in this folder so that it loads them.

| Agent | Job | Can change files |
|---|---|---|
| Lead (the main session) | Picks the next task from `PLAN.md`, hands it out, merges into `develop` | Yes |
| `builder` | Writes the code for one task | Yes |
| `tester` | Writes tests from the task's requirements | Tests only, by instruction |
| `reviewer` | Looks for bugs and broken rules | No |
| `security-checker` | Attacks the change with hostile email, and looks for leaks | Tests only, by instruction |

## The loop

1. The lead writes the task: what to build, and how to tell it is done.
2. `builder` builds it on a feature branch.
3. `tester` adds tests from the task.
4. `reviewer` reads the full diff, including removed lines, which the lead supplies. `security-checker` attacks the result.
   Tests they or `tester` add are committed by the lead.
5. `builder` fixes the real problems, and both check again. After 3 rounds that still fail, the task stops and the lead tells the user why.
6. The lead opens a pull request into `develop`, and merges it once tests, lint and both reviews pass.
   It merges with `scripts/merge_to_develop.sh`, which refuses any other target branch and any failed test.
7. At the end of a phase, the lead opens a pull request from `develop` to `main`, with what changed, what was checked and what is
   still doubtful. **Only the user approves it.**

## What protects `main`

- The agents' instructions.
- `.claude/settings.json`, which asks the user before a direct `gh pr merge` or the usual ways of pushing to `main`, and blocks
  force pushes. It also stops agents opening credential, database, log and saved email files.

These catch mistakes. They are not a guarantee: they match the text of a command, so an unusual command or a script can get past
them.

GitHub has a rule for `main` too: changes need a pull request with a code owner's review, and force pushes and deletion are blocked.
The repo's owner can bypass the review on a pull request. The agents use the owner's GitHub account, so GitHub can't tell them apart.
