# Datasets

Public email used to build and score the filter. It is real people's mail, so it stays in `datasets/`, which Git ignores.

```
uv run python scripts/get_datasets.py
```

This downloads each file once (about 150 MB), checks it against `datasets.lock.json`, and prints the counts below. It needs
`bsdtar` for the `.7z` files. macOS has it. On Ubuntu, install `libarchive-tools`.

A file that is already there is never fetched again. The owner of the Untroubled archive blocks addresses that refetch, so
keep `datasets/` rather than deleting it. A file that doesn't match the lock file stops the script, which names it. If that
happens to a download, nothing is saved, so don't run the script again until you know why. `--pin-new` adds missing entries to
the lock file and never changes one.

## Sources

| Source | Holds | Age | Licence |
|---|---|---|---|
| [SpamAssassin public corpus](https://spamassassin.apache.org/old/publiccorpus/): easy ham, hard ham and spam | Good mail and spam. Hard ham is good mail that looks like spam | About 2002 | None stated. Copyright stays with the senders |
| [Untroubled spam archive](https://untroubled.org/spam/), Bruce Guenter: 2025, and January to November 2026 | Spam sent to trap addresses | 2025-2026 | "Permission is hereby granted to use this archive without restriction" |
| [Phishing corpus](https://monkey.org/~jose/phishing/), Jose Nazario: 2024 and 2025 | Phishing from one person's inbox, classified by hand | 2024-2025 | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/), which requires this credit |
| [Apache mailing lists](https://lists.apache.org/): 9 user lists and `announce` | Public list mail, assumed good and not checked by hand | March 2025 to October 2026 | None stated. Copyright stays with the authors |

`inbox_guard/datasets.py` lists the exact files. The Apache lists are there because all the other good mail is from 2002, so a
filter could score well by telling old mail from new.

Apache builds its files on request. Four were fetched again within the hour and were identical. If a list is changed
later, for example because a message is removed, a new download stops with a mismatch. Existing copies keep working.

## Counts

| Source | Label | Era | Tuning | Test | All |
|---|---|---|---|---|---|
| `spamassassin-easy` | good | old | 2,005 | 1,895 | 3,900 |
| `spamassassin-hard` | good | old | 121 | 129 | 250 |
| `apache` | good | recent | 1,669 | 1,291 | 2,960 |
| `spamassassin-spam` | spam | old | 900 | 996 | 1,896 |
| `untroubled` | spam | recent | 19,155 | 18,877 | 38,032 |
| `nazario` | spam | recent | 456 | 427 | 883 |
| **All** | **good** | | **3,795** | **3,315** | **7,110** |
| **All** | **spam** | | **20,511** | **20,300** | **40,811** |

Dropped: 5 files that hold commands, 1 mailbox bookkeeping entry and 8 exact duplicates. No content had both labels.

## The split

- Messages are in one group if they share a subject or a body, including through a chain of other messages. The whole group
  goes to one side. That is all the split guarantees: **no compared subject and no compared body is on both
  sides.** A thread
  stays together only while its messages keep the subject or the body, and near-copies can cross.
- Subjects are compared without reply marks, list tags, case, digits, punctuation, spaces and words that hold an email
  address. If that leaves nothing, the words in brackets or next to an address are kept. A subject with no letters, such as
  only digits or symbols, ties nothing together. Only the first 2,000 bytes count.
- Bodies are compared by their decoded text with spacing evened out, so encoding and MIME boundaries don't matter. If the
  text is 40 bytes or less, the attachments count too. If it is still that short, the body ties nothing together.
- Only the first 500 KB of decoded content counts, read from at most the first 1 MB of the body.
- A body that the parser can't handle is compared undecoded, in full. That covers parser errors, bodies with nothing to
  decode, delivery reports, and bodies with very many parts.
- A hash of the group's smallest key picks the side, so file order and the computer don't matter.
- **The split depends on which messages are present**, because one message can join two groups. That is safe because the lock
  file pins every file. Both loading functions refuse to run if a file is missing, changed or left out. Changing the list of
  files changes the split, so don't do it once tuning has started.
- The largest group is 143 of 7,110 good messages (2.0%) and 211 of 40,811 spam messages (0.5%).
- `load_tuning()` returns the tuning set only. The test set needs `load_final_test_set_to_score_once()`, which is for the single
  final score at the end of phase 2.
- An mbox separator line is not part of the message, so it is removed, and the escaping Apache's files add to body
  lines starting with "From " is undone. Nothing else in a message is changed.

## Headers that give the source away

Measured on the tuning set, by header name only. A filter that uses these would learn which archive a message came from, not
whether it is spam. **Don't use them as signals without checking this table.**

| Source | In at least 90% of it, and rare in most others |
|---|---|
| `untroubled` | `Content-Length` |
| `nazario` | `Status`, `X-Status`, `X-Keywords`, `X-UID`, `X-FDA`, `X-HE-Meta`, `X-HE-Tag`, `X-Rspam-User`, `X-Rspamd-Queue-Id`, `X-Rspamd-Server`, `X-Stat-Signature`, `X-Spam-Status`, `ARC-Seal`, `ARC-Message-Signature`, `ARC-Authentication-Results`, `Authentication-Results` |
| `apache` | `Mailing-List`, `X-Original-To`, `List-Id`, `List-Post`, `List-Help`, `Authentication-Results` |
| SpamAssassin sources | None |

- **Sender checks can't be judged on most of this mail.** `Authentication-Results` is in all `apache` and `nazario` messages,
  2% of `untroubled` and none of the 2002 mail. Treating a missing result as bad would catch the trap mail for the wrong reason.
- **List headers point to good mail here.** `List-Id` is in all `apache` mail, 69% of `spamassassin-easy` and 8% of `untroubled`.
  In a real inbox, bulk mail has it too.
- **Other filters' verdicts are in some messages.** `X-Spam-Status` is in all of `nazario` and 58% of `apache`, and
  `X-Spam-Flag`, `X-Spam-Level`, `X-Spam-Score` and `X-Virus-Scanned` are in 58% of `apache`. About 12% of `apache` has
  Microsoft's `X-Forefront-Antispam-Report` and `X-Microsoft-Antispam`. None of these should be used, or shown to the model.

## Limits

- There is no recent personal mail, receipts or newsletters among the good mail. The nearest is hard ham, from 2002. The test
  set's 1 in 200 limit is therefore judged on mailing lists and 2002 mail, not on a present-day inbox.
- Cold sales email, a main target of this app, is probably thinly represented. No source labels it.
- All recent good mail is technical mailing-list mail, so it shares topics and layout as well as headers.
- `untroubled` is 93% of the spam, so report scores for each source as well as overall.
- Campaigns that change both the subject and the body a little each time can land on both sides, and so can a thread whose
  subject changes. The share of spam caught may therefore look slightly better than it is.
- Two undecoded bodies, in 6 `untroubled` messages, are on both sides. The bytes are the same, but the messages declare
  different transfer encodings, so they decode to different content.
- Six groups hold both good mail and spam, because they share a subject or body. The largest has 2 good and 160 spam
  messages. All keep their own labels.
- The size of a download and of an unpacked archive isn't capped. Check the counts whenever a new file is pinned.
- A few Apache messages may be spam that got through to a list.
