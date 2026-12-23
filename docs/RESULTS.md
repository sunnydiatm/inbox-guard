# Results

Each score comes from running a filter on labelled public email. **Good filtered** is the harmful mistake: a wanted email that would
have left the inbox. The target is at most 1 in 200, decided on the exact counts, not the rounded percentage. **Spam caught** is the
share of spam that would have left the inbox. An email the filter is **unsure** about stays in the inbox, and so does one where it
stops with an **error**. Both are counted separately. A score with any error isn't valid and never passes, because a filter that
fails on everything also filters no good email. It is still a fail if too many good emails were filtered. The
**95% range** shows how far the true rate could plausibly be from the measured one, so a pass on few emails proves little. It covers
chance only, not how much the public email differs from a real inbox. A dash means there was nothing to measure. Slow filters may be
scored on a **sample** from each source, which is labelled as one: read its rates source by source, because the bottom row is not
weighted to match the full set. Only spam can be sampled and still give a pass or fail, which needs every good email to be scored.

**A pass means something only next to the spam caught.** The first entry is a baseline that keeps all mail. It passes the target and
catches nothing, so a real filter has to pass and also catch spam.

The line with the target therefore also shows the spam caught and the share of emails the filter was unsure about.

Each entry is the unchanged output of `uv run python scripts/score.py <filter name>`, with any options it was given. A limit on spam
shows in the entry as a sample. The datasets folder doesn't, and can't change a score, because every file is checked.

## Filter: keep-everything

Split: tuning

Scored: 3,795 good and 20,511 spam

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 0.00%. Unsure: 0.00% of good and 0.00% of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,669, 0.00% (0.00% to 0.23%) | - | 0 | - | 0 | - |
| nazario | recent | - | 0 of 456, 0.00% (0.00% to 0.84%) | - | 0 | - | 0 |
| spamassassin-easy | old | 0 of 2,005, 0.00% (0.00% to 0.19%) | - | 0 | - | 0 | - |
| spamassassin-hard | old | 0 of 121, 0.00% (0.00% to 3.08%) | - | 0 | - | 0 | - |
| spamassassin-spam | old | - | 0 of 900, 0.00% (0.00% to 0.43%) | - | 0 | - | 0 |
| untroubled | recent | - | 0 of 19,155, 0.00% (0.00% to 0.02%) | - | 0 | - | 0 |
| All |  | 0 of 3,795, 0.00% (0.00% to 0.10%) | 0 of 20,511, 0.00% (0.00% to 0.02%) | 0 | 0 | 0 | 0 |

Run: 2026-12-23, commit 483ef26, no uncommitted changes

## Filter: lists

Split: tuning

Scored: 3,795 good and 20,511 spam

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 0.00%. Unsure: 100.00% of good and 100.00% of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,669, 0.00% (0.00% to 0.23%) | - | 1,669 | - | 0 | - |
| nazario | recent | - | 0 of 456, 0.00% (0.00% to 0.84%) | - | 456 | - | 0 |
| spamassassin-easy | old | 0 of 2,005, 0.00% (0.00% to 0.19%) | - | 2,005 | - | 0 | - |
| spamassassin-hard | old | 0 of 121, 0.00% (0.00% to 3.08%) | - | 121 | - | 0 | - |
| spamassassin-spam | old | - | 0 of 900, 0.00% (0.00% to 0.43%) | - | 900 | - | 0 |
| untroubled | recent | - | 0 of 19,155, 0.00% (0.00% to 0.02%) | - | 19,155 | - | 0 |
| All |  | 0 of 3,795, 0.00% (0.00% to 0.10%) | 0 of 20,511, 0.00% (0.00% to 0.02%) | 3,795 | 20,511 | 0 | 0 |

Run: 2026-12-23, commit ea56311, no uncommitted changes

**Why `lists` filters nothing:** its lists are empty. Public email has no owner whose block list, keep list or contacts could be used,
and lists built from the labels would only measure the answers we put in. So this pass says nothing about how good the step is. Made-up
emails in the tests show that it follows its rules, and the trial week will measure it on real lists.
