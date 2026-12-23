# The agent team

Defined in `.claude/agents/`. Start Claude Code in this folder so that it loads them.

| Agent | Job | Can change files |
|---|---|---|
| Lead (the main session) | Picks the next task from `PLAN.md`, hands it out, opens the pull request | Yes |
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
6. The lead opens a pull request with what changed, what was checked and what is still doubtful.
7. **The user reviews and merges it.** Agents carry on only with work that doesn't depend on it.

## What enforces the user's review

Mostly the agents' instructions. `.claude/settings.json` blocks some merge and push commands, but misses others, such as a plain
`git push` while on `main`. GitHub does not enforce it either: branch protection on a private repo needs a paid plan.
