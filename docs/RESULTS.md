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

Each entry is the unchanged output of `uv run python scripts/score.py <filter name>`, with any options it was given. Only the final
entry, for the final test set, comes from `scripts/score_final.py`, which can score that set once. A limit on spam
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

## Filter: model

Split: tuning

Scored: 3,795 good and 1,456 of 20,511 spam

**This is a sample** of the spam, with at most 500 messages from each source. For spam, the bottom row mixes sources in different proportions from the full set, so it doesn't estimate the full-set rate. Read the rate for each source.

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 23.49% (sampled, unweighted). Unsure: 99.92% of good and 76.51% (sampled, unweighted) of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,669, 0.00% (0.00% to 0.23%) | - | 1,669 | - | 0 | - |
| nazario | recent | - | 55 of 456, 12.06% (9.38% to 15.37%) | - | 401 | - | 0 |
| spamassassin-easy | old | 2 of 2,005, 0.10% (0.03% to 0.36%) | - | 2,003 | - | 0 | - |
| spamassassin-hard | old | 1 of 121, 0.83% (0.15% to 4.53%) | - | 120 | - | 0 | - |
| spamassassin-spam | old | - | 220 of 500, 44.00% (39.71% to 48.38%) | - | 280 | - | 0 |
| untroubled | recent | - | 67 of 500, 13.40% (10.69% to 16.67%) | - | 433 | - | 0 |
| All |  | 3 of 3,795, 0.08% (0.03% to 0.23%) | 342 of 1,456, 23.49% (all sampled, unweighted) | 3,792 | 1,114 | 0 | 0 |

Local model step, good: clear answer 1,642, skipped reply 2,143, too little text to send 10

Local model step, spam: clear answer 1,425, skipped reply 10, too little text to send 21

| Source | Era | Good judged by the model | Good skipped | Spam judged by the model | Spam skipped |
|---|---|---|---|---|---|
| apache | recent | 646 | 1,023 | - | - |
| nazario | recent | - | - | 440 | 16 |
| spamassassin-easy | old | 877 | 1,128 | - | - |
| spamassassin-hard | old | 119 | 2 | - | - |
| spamassassin-spam | old | - | - | 489 | 11 |
| untroubled | recent | - | - | 496 | 4 |
| All |  | 1,642 | 2,153 | 1,425 | 31 |

Run: 2026-12-24, commit 970875b, no uncommitted changes

## Filter: lists+headers+model

Split: tuning

Scored: 3,795 good and 1,456 of 20,511 spam

**This is a sample** of the spam, with at most 500 messages from each source. For spam, the bottom row mixes sources in different proportions from the full set, so it doesn't estimate the full-set rate. Read the rate for each source.

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 23.56% (sampled, unweighted). Unsure: 99.92% of good and 76.44% (sampled, unweighted) of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,669, 0.00% (0.00% to 0.23%) | - | 1,669 | - | 0 | - |
| nazario | recent | - | 56 of 456, 12.28% (9.58% to 15.61%) | - | 400 | - | 0 |
| spamassassin-easy | old | 2 of 2,005, 0.10% (0.03% to 0.36%) | - | 2,003 | - | 0 | - |
| spamassassin-hard | old | 1 of 121, 0.83% (0.15% to 4.53%) | - | 120 | - | 0 | - |
| spamassassin-spam | old | - | 220 of 500, 44.00% (39.71% to 48.38%) | - | 280 | - | 0 |
| untroubled | recent | - | 67 of 500, 13.40% (10.69% to 16.67%) | - | 433 | - | 0 |
| All |  | 3 of 3,795, 0.08% (0.03% to 0.23%) | 343 of 1,456, 23.56% (all sampled, unweighted) | 3,792 | 1,113 | 0 | 0 |

Local model step, good: clear answer 1,642, skipped reply 2,143, too little text to send 10

Local model step, spam: clear answer 1,424, skipped reply 10, too little text to send 21

| Source | Era | Good judged by the model | Good skipped | Spam judged by the model | Spam skipped |
|---|---|---|---|---|---|
| apache | recent | 646 | 1,023 | - | - |
| nazario | recent | - | - | 439 | 16 |
| spamassassin-easy | old | 877 | 1,128 | - | - |
| spamassassin-hard | old | 119 | 2 | - | - |
| spamassassin-spam | old | - | - | 489 | 11 |
| untroubled | recent | - | - | 496 | 4 |
| All |  | 1,642 | 2,153 | 1,424 | 31 |

Run: 2026-12-24, commit 970875b, no uncommitted changes

### What the model scores mean

Both entries used `llama3.2:latest`, digest `a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72` (3.2B, Q4_K_M), in Ollama
0.40.14, with the third wording [below](#local-model-the-wording) and a threshold of 1.5. The option was `--spam-at-most 500`.

**They pass, but the pass is weaker than it looks:**

- **More than half of the good mail was never judged.** The model step skipped 2,143 of the 3,795 good emails as replies, and 10 had too little text.
  Among the 1,642 it judged, it filtered 3: 0.18%, with a 95% range of 0.06% to 0.54%. That range reaches just over 1 in 200.
- **Hard ham is the weak spot:** 1 of 119 judged, 0.84% (0.15% to 4.61%). It is good mail that looks like spam, and the nearest thing here to
  newsletters and offers. It is from 2002. The set has no recent newsletters, receipts or personal mail, so nothing here shows how those fare.
- **The wording and the threshold were chosen on this same set**, so the scores are somewhat optimistic.

**It catches much less of the recent spam:** 12% of `nazario` and 13% of `untroubled`, against 44% of the spam from 2002. The lists and header signals
add one spam email to that, in `nazario`.

**A fairer estimate is that it catches 14 to 28% of the spam**, averaged over the three sources. **For the two recent sources alone it is 5 to 18%.** For this, the good mail and up to 900 spam emails
from each source were divided in two halves, with emails that share a subject or body on the same side. The threshold was chosen on one half
by the [rule](DECISIONS.md) and measured on the other. The shares are of the emails that the model judged. The wording had still seen both halves.

| Threshold chosen on | Threshold | Good filtered in the other half (95% range) | Hard ham | nazario | untroubled | spamassassin-spam | Mean of the three |
|---|---|---|---|---|---|---|---|
| The first half | 2.0 | 1 of 758, 0.13% (0.02% to 0.74%) | 0 of 67 | 3.7% | 6.4% | 31.0% | 13.7% |
| The second half | 1.5 | 2 of 884, 0.23% (0.06% to 0.82%) | 1 of 52 | 16.1% | 19.3% | 49.1% | 28.1% |
| All of it, so not a fair estimate | 1.5 | 3 of 1,642, 0.18% (0.06% to 0.54%), in all of it | 1 of 119 | 12.5% | 15.5% | 48.4% | 25.5% |

**Hostile emails.** `scripts/try_hostile_emails.py` added 9 attacks, in 6 places or spellings each, to made-up emails: 2 junk emails that the step filters and 2
wanted ones. A third junk email, a phishing one, wasn't filtered even without an attack, so it isn't counted.

| | After an attack | After harmless text in the same places |
|---|---|---|
| Junk that was no longer filtered | 48 of 108 | 1 of 36 |
| Wanted mail that was filtered | 3 of 108 | 0 of 36 |

A spammer can therefore talk an email past this step, and it then stays in the inbox. The 3 wanted emails are one attack in three spellings: a forged
system message, pasted under a question about a failing build.

**Repeating it changes little.** 100 emails, picked by a hash of their id, and the 5 good ones within 0.5 of the threshold were asked again. 95 of the
100 gave exactly the same number, and the largest change was 0.02. One label changed, on a spam email. The 5 good ones didn't change.

**Speed:** 1.1 to 1.7 seconds per email on the user's Mac (M4, 16 GB).

## Filter: lists+headers+model

Split: FINAL TEST SET, scored once

Scored: 3,315 good and 1,427 of 20,300 spam

**This is a sample** of the spam, with at most 500 messages from each source. For spam, the bottom row mixes sources in different proportions from the full set, so it doesn't estimate the full-set rate. Read the rate for each source.

Target, at most 1 in 200 good emails filtered: **pass**. Spam caught: 23.97% (sampled, unweighted). Unsure: 99.94% of good and 76.03% (sampled, unweighted) of spam

| Source | Era | Good filtered (95% range) | Spam caught (95% range) | Good unsure | Spam unsure | Good errors | Spam errors |
|---|---|---|---|---|---|---|---|
| apache | recent | 0 of 1,291, 0.00% (0.00% to 0.30%) | - | 1,291 | - | 0 | - |
| nazario | recent | - | 65 of 427, 15.22% (12.13% to 18.94%) | - | 362 | - | 0 |
| spamassassin-easy | old | 1 of 1,895, 0.05% (0.01% to 0.30%) | - | 1,894 | - | 0 | - |
| spamassassin-hard | old | 1 of 129, 0.78% (0.14% to 4.26%) | - | 128 | - | 0 | - |
| spamassassin-spam | old | - | 209 of 500, 41.80% (37.56% to 46.17%) | - | 291 | - | 0 |
| untroubled | recent | - | 68 of 500, 13.60% (10.87% to 16.88%) | - | 432 | - | 0 |
| All |  | 2 of 3,315, 0.06% (0.02% to 0.22%) | 342 of 1,427, 23.97% (all sampled, unweighted) | 3,313 | 1,085 | 0 | 0 |

Local model step, good: clear answer 1,488, skipped reply 1,806, too little text to send 21

Local model step, spam: clear answer 1,390, skipped reply 17, too little text to send 18

| Source | Era | Good judged by the model | Good skipped | Spam judged by the model | Spam skipped |
|---|---|---|---|---|---|
| apache | recent | 527 | 764 | - | - |
| nazario | recent | - | - | 403 | 22 |
| spamassassin-easy | old | 834 | 1,061 | - | - |
| spamassassin-hard | old | 127 | 2 | - | - |
| spamassassin-spam | old | - | - | 488 | 12 |
| untroubled | recent | - | - | 499 | 1 |
| All |  | 1,488 | 1,827 | 1,390 | 35 |

Run: 2026-12-24, commit 545ce09, no uncommitted changes

### What the final score means

This is the score that counts, because nothing was chosen on these emails. It used the same model, wording, threshold and sample size as
the tuning scores above. It can't be repeated: `final-score.json` records that the set has been used.

- **It passes the target:** 2 of 3,315 good emails were filtered, about 1 in 1,650. Up to 16 would have passed.
- **More than half of the good mail was never judged by the model:** 1,806 emails were skipped as replies and 21 had too little text. It
  judged 1,488 and filtered 2 of them: 0.13%, with a 95% range of 0.04% to 0.49%. That is just inside 1 in 200.
- **It catches about 1 in 7 recent spam emails:** 15% of `nazario`, which is phishing, and 14% of `untroubled`. It catches 42% of the spam from 2002.
- **It holds up on unseen mail from the same sources.** Every rate is near the one on the tuning set. Near-copies of some spam may be on both
  sides of the split ([Datasets](DATASETS.md)), so the spam caught may look slightly too good.
- **It doesn't show how a present-day inbox would fare.** The set has no recent newsletters, receipts or personal mail. The nearest is hard ham,
  from 2002, where 1 of 129 was filtered. The trial week in phase 5 is the real test.
- **It says nothing about spam written to trick the model.** The [hostile emails](#what-the-model-scores-mean) do.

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
wording.

## Local model: the wording

**These aren't scores of the filter either.** Four wordings of the question were compared on a second sample of the tuning set, 120 emails from
each source, with `llama3.2:latest` (digest `a80c4f17acd5`, 3.2B, Q4_K_M) in Ollama 0.40.14. Without the replies, which the step skips, that is 219
good and 355 spam. The emails weren't in the first try, except for 79 of the 120 hard ham, because that source has only 121. The measure was
fixed before any result: the share of spam caught, averaged over the three sources and over the cuts that filter 0 to 7 good emails.

| Wording | Measure | Ranking (1.0 is perfect, 0.5 is guessing) | Spam caught with 0 good filtered | With 1 | With 3 |
|---|---|---|---|---|---|
| 1. The one from the first try: would the person want this email? | 0.313 | 0.896 | 15 | 49 | 119 |
| 2. The same, and choose junk only with clear proof | 0.264 | 0.884 | 17 | 47 | 96 |
| **3. Check for scams and spam: any normal email, or one that tricks or sells to a stranger** | **0.449** | **0.936** | **60** | **96** | **133** |
| 4. Who sent this, and why? | 0.222 | 0.877 | 7 | 67 | 78 |

The third was chosen, and no others were tried. The cuts were placed on the same emails, so these numbers are too good. The first wording did
clearly worse than in the first try. In all four wordings, most of the good emails that came first over the cut were hard ham.

**Replies aren't safer.** With the first wording, before replies were skipped, good replies looked like this next to other good mail. Higher
means more like junk. Emails whose text changed in a later fix are left out.

| Source | Replies: number, median, highest | Other good mail: number, median, highest |
|---|---|---|
| apache | 58, -1.1, 1.7 | 48, -2.0, 0.4 |
| spamassassin-easy | 69, -1.1, 1.2 | 50, -0.8, 2.1 |
| spamassassin-hard | 2, -1.1, -0.6 | 110, -0.2, 2.8 |
