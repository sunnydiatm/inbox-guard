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

Run: 2026-12-23, commit f8fc846, no uncommitted changes

**Why `lists` filters nothing:** its lists are empty. Public email has no owner whose block list, keep list or contacts could be used,
and lists built from the labels would only measure the answers we put in. So this pass says nothing about how good the step is. Made-up
emails in the tests show that it follows its rules, and the trial week will measure it on real lists.

## Filter: headers

Split: tuning

Scored: 3,795 good and 20,511 spam

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 0.08%. Unsure: 100.00% of good and 99.92% of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,669, 0.00% (0.00% to 0.23%) | - | 1,669 | - | 0 | - |
| nazario | recent | - | 1 of 456, 0.22% (0.04% to 1.23%) | - | 455 | - | 0 |
| spamassassin-easy | old | 0 of 2,005, 0.00% (0.00% to 0.19%) | - | 2,005 | - | 0 | - |
| spamassassin-hard | old | 0 of 121, 0.00% (0.00% to 3.08%) | - | 121 | - | 0 | - |
| spamassassin-spam | old | - | 0 of 900, 0.00% (0.00% to 0.43%) | - | 900 | - | 0 |
| untroubled | recent | - | 16 of 19,155, 0.08% (0.05% to 0.14%) | - | 19,139 | - | 0 |
| All |  | 0 of 3,795, 0.00% (0.00% to 0.10%) | 17 of 20,511, 0.08% (0.05% to 0.13%) | 3,795 | 20,494 | 0 | 0 |

Run: 2026-12-23, commit 34ac271, no uncommitted changes

## Filter: lists+headers

Split: tuning

Scored: 3,795 good and 20,511 spam

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 0.08%. Unsure: 100.00% of good and 99.92% of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,669, 0.00% (0.00% to 0.23%) | - | 1,669 | - | 0 | - |
| nazario | recent | - | 1 of 456, 0.22% (0.04% to 1.23%) | - | 455 | - | 0 |
| spamassassin-easy | old | 0 of 2,005, 0.00% (0.00% to 0.19%) | - | 2,005 | - | 0 | - |
| spamassassin-hard | old | 0 of 121, 0.00% (0.00% to 3.08%) | - | 121 | - | 0 | - |
| spamassassin-spam | old | - | 0 of 900, 0.00% (0.00% to 0.43%) | - | 900 | - | 0 |
| untroubled | recent | - | 16 of 19,155, 0.08% (0.05% to 0.14%) | - | 19,139 | - | 0 |
| All |  | 0 of 3,795, 0.00% (0.00% to 0.10%) | 17 of 20,511, 0.08% (0.05% to 0.13%) | 3,795 | 20,494 | 0 | 0 |

Run: 2026-12-23, commit 34ac271, no uncommitted changes

**`headers` catches almost nothing: 17 of 20,511.** It skips replies, meaning any email with `In-Reply-To` or `References`. So it really looks at only
**1,652 of the 3,795 good emails** and 20,466 of the 20,511 spam emails. The 0 good emails filtered are therefore weaker evidence than the
table suggests: 1,018 of the 1,669 `apache` emails were skipped. Each signal's own hits:

| Signal, in the subject or sender name | apache | spamassassin-easy | spamassassin-hard | nazario | spamassassin-spam | untroubled |
|---|---|---|---|---|---|---|
| At least 3 hidden characters inside words | 0 | 0 | 0 | 0 | 0 | 12 |
| Foreign letters posing as Latin ones | 0 | 0 | 0 | 1 | 0 | 4 |

Tried and rejected, mostly because honest mail in a real inbox does the same ([Decisions](DECISIONS.md) has the reasons):

| Signal | Good hit, of 3,795 | Spam hit, of 20,511 |
|---|---|---|
| No Message-ID | 0 | 414 |
| No usable From | 0 | 129 |
| No Date | 0 | 183 |
| Reply-To at a free mail provider, From elsewhere | 2 | 368 |
| The same, and no receiver shown | 0 | 60 |
| The same, and a subject mostly in capitals | 0 | 93 |
| From and Reply-To at two different free mail providers | 0 | 22 |
| Sender name holds the receiver's own domain | 0 | 126 |
| Sender name holds another domain than the address | 27 | 276 |
| "Re:" without a header that ties it to an earlier email | 158 | 437 |
| Subject mostly in capitals | 5 | 478 |
| Bold or script letters from the mathematical alphabet | 0 | 18 |

The signals were chosen on this same set, so these scores are somewhat optimistic. The look-alike rule was
narrowed after a first run that caught 18, because it would have filtered honest Russian mail. No good email was hit, but with 3,795 good emails the
true rate could still be up to 0.10%, or 0.23% among the 1,652 good emails the step looked at, and the set has no recent personal mail.

## Local model: a first try

**These aren't scores of a filter in this repo.** They come from a quick trial on a small sample of the tuning set, 80 emails from each source
(240 good and 240 spam), run by a throwaway script and not by `scripts/score.py`. They only served to choose what to build.

| Model | Question | Result |
|---|---|---|
| `gemma4:e2b` | Label the email keep, filter or unsure | It hid 4 to 84% of the good mail, depending on the source |
| `gemma4:e2b` | Answer with one letter, used as a confidence | At best 42 of 240 spam caught with no good email filtered |
| `llama3.2` | One letter, with A for wanted and B for junk | 79 of 240 spam caught with no good email filtered, and 124 with 4 good ones filtered |
| `llama3.2` | The same with the letters swapped | Useless: it ranked good mail as worse than spam |

The cut was chosen on the same emails, so these numbers are too good. That swapping the letters breaks it shows how much depends on the
wording. The step itself hasn't been scored yet, and filters nothing until it is.
