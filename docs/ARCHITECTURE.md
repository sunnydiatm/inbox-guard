# Architecture

This is the proposed design. Nothing here is built until `PLAN.md` ticks it off.

```
Gmail -> guard -> lists -> header signals -> local model -> decision -> label or leave
                                                               |
                         chat page  <---->  local database  <--+
```

## Parts

- **Guard:** a background process that checks for new mail every few minutes.
- **Filter:** decides keep or filter, with a reason. The first step that is sure wins:
  1. The user's block list, then their keep list and people they have written to. A keep match needs the exact address and
     a passed sender check (DMARC), read only from the result Gmail added. A forged sender goes on to the next steps.
  2. Header signals: a subject or sender name with hidden characters inside words, or with foreign letters posing as Latin
     ones. This step can only filter, never keep, because a sender can write any header. A failed sender check isn't a signal
     for now. Forwarded and list mail often fails honestly, and public email can't show how often. List headers aren't
     either: in the tuning set they are far more common in good mail than in spam. Replies, meaning any email with `In-Reply-To`
     or `References`, are skipped.
  3. A local Ollama model. It answers with one letter, wanted or junk, and the step uses how much more likely the model found one
     than the other. Only a number above a fixed threshold filters. Anything else is no opinion, and so is an email with little text.
     If the model is slow or unavailable, the email waits in the inbox and is tried again.
     Replies, meaning any email with `In-Reply-To` or `References`, aren't sent to the model. The step can't keep an email either. The
     threshold was chosen on the tuning set.
- **Mailbox:** the only code that talks to Gmail. It can list, read, move out of the inbox and undo that, and has no function to
  delete or send. The guard uses the interface in `mailbox.py`. Only a fake for the tests implements all of it. The real Gmail is
  connected for reading only:
  - `google_http.py` sends every request to Google, and refuses all but a short list.
  - `google_sign_in.py` signs in with the browser, keeps the two private files, renews the access and signs out.
  - `gmail.py` lists what was delivered to the inbox since the last time, and gives a message's exact bytes and its labels.
    If Gmail doesn't have the history, it lists by the time of arrival and says so. That can include mail the user
    moved into the inbox, so the guard may record it but never move it.
  - `gmail_mailbox.py` connects it to the guard, through the interface in `mailbox.py`. It refuses every change without a request.
- **Database:** a local SQLite file of decisions, lists and undo history, kept outside the repo in
  `~/Library/Application Support/inbox-guard/`. Only the user can read the folder and its files. A decision holds the message id,
  verdict, fixed reason and times. Only the lists hold addresses. The app refuses a file from another version of itself, and leaves it
  as it is.
- **Chat:** a web page served only to this computer. The model turns a request into one of a fixed set of commands, and code runs it.

## One round of the guard

`Guard.check_mail()` in `guard.py` does one round, and `scripts/watch.py` starts it. Only one guard can be in a round: a second one stops at once
and says so. The round lists the new messages and stores their ids together with the place where the next listing goes on. Then it
settles earlier changes, loads the lists, and takes each new message by itself. New mail goes before second tries, also if it comes in
during the round:

1. Count the try.
2. Read the email, run the filter and record the decision. In watch-only mode, or if the verdict isn't "filter", it ends here.
3. Read the labels, and once more whether moving is on. If the user has moved or deleted the email meanwhile, leave it.
4. Record that the move starts, make it, and record that it is done.

**Only newly delivered mail is judged.** Mail that was there before the first start isn't. Neither is mail that the user put into the
inbox, for example from spam or the archive. If Gmail's history no longer goes back far enough, what counts is when an email arrived. That
can't tell a new email from one that the user rescued from spam, so what is found this way is judged and recorded, but never moved. Each message is judged to an end once.

**If the program dies or the outcome of a move is unknown**, the labels show it. An email with the app's label and without `INBOX` was
moved. A move is never repeated, also not after a plain error, because the user may have put the email back themselves. So a failed
move leaves some spam in the inbox.

**A move can take effect late**, after its request failed and the labels still showed `INBOX`. So once the app has tried to move an
email, it is final as "left" or "undone" only after a later round has read its labels again. If the email was moved after all, that
is recorded if moving is still on. Otherwise it is put back, and the round after that looks once more. A move that
takes effect even later than this isn't noticed, but the user can still undo it.

**Errors:** an email gets 3 tries, one in each round, and then stays in the inbox for good. After an error of the mailbox or the model,
the app finds out whose problem it is: it reads up to 3 emails that it could read before, or asks the model about a made-up text. If that
works, the try counts and the round goes on. If not, it is an outage: the round ends, says so, and the try doesn't count. A database or
a list that can't be used is an outage as well. If the database can't even record that a try doesn't count, that is done in the next round, but only if the app keeps running until
then. An outage that is over by the time of the check can't be noticed, so that try counts.

The model is asked about the made-up text at most 5 times in a round. After that, an email that fails in the model waits without
losing a try, and no more second tries start in that round. New mail always goes first. If no email could ever be read, the app can't
tell whose problem it is, and waits.

Settling a move or an undo has no limit, but costs one attempt in each round.

**Undo** adds `INBOX` and removes the app's label, only for an email that the app moved, or tried to. The user asked for it, so it does
this wherever they have moved the email since, unless it is in the trash or in spam. If the email is in the inbox without the app's
label, there is nothing to do. A lock keeps an undo and a move from mixing, also between two programs. An undo doesn't wait for
a round to end, and gives up after 5 seconds if a change by another program takes too long. Trying again is safe.

**Known limits:** an email that still waits, for example because the model is off, is judged later even if the user archived it and
moved it back to the inbox meanwhile. An undo works then too. An email that takes the model down each time is never given up, and ends
each round in which it is tried. Its later tries come after the new mail, but its first one ends the round before the new mail behind it.
With several such emails in each round, new mail waits longer and longer. If 5 or more new emails fail in the model in every round, they
use up the 5 checks, and second tries wait until that stops. New good mail is still handled at once. In both cases the mail stays in the
inbox, unfiltered. A change to a list counts from the next round. The later round that looks for a
late move can come only moments after the move, for example after a restart, and then misses one that is later still. A folder above
the app's own can pass on a macOS access list that lets others read the files. Deleting a lock file by hand while the app runs makes
its lock useless.

## Watch-only mode

`scripts/watch.py` is the program that the user starts. It checks that the model, the database and the sign-in can be used, and says what
is wrong if not. Then it does a round every 5 minutes until Ctrl+C.

- **It can't move mail.** The sign-in allows only reading, only GET requests can go to Gmail, and the mailbox refuses every change. The
  program also doesn't start if moving is switched on, and stops before the next round if that happens later.
- **An outage** is shown with its reason, and the next round comes by itself. After repeated failures, the wait doubles up to 30 minutes.
  A new sign-in is noticed without a restart.
- **While the Mac sleeps**, nothing runs. The wait goes by the wall clock too, so a round starts soon after the Mac wakes.
- **A restart** goes on where it stopped, because each decision is saved at once. An email that was being checked is checked again.
  Stopping counts as one of its 3 tries.
- **Two copies** do no harm. If one is in the middle of a round, the other says so and tries again after the usual wait.
- **A database from another version** isn't used, also not for the summary. The program says how to delete it, and what is lost.
- **The screen** shows counts and fixed text. `--summary` (`summary.py`) counts the decisions by the day they were made, and by reason.
  Emails that look unwanted but were found by time, without Gmail's history, are counted apart, because they would stay in the inbox. Only `--links` says which
  emails they are about: the time of the decision, the fixed reason, and a link to Gmail with the message id. Nothing is written to a log
  file, so outages are only in the window where the program runs.
- **Another account:** the app can't tell if the user signs in to another one. The database has to be removed first.

## Safety

These are requirements for the phases that build each part, and each needs a test.

- **Hostile email:** the filter model gets no tools. It writes one letter, and only the
  probabilities of the two letters are used. If that letter isn't also the likeliest one, there is no opinion. Reasons are fixed text.
  It sees From, Subject and the readable body, cut to a fixed length and inside marks. Angle brackets in the email become round ones, so it can't write the end mark or a control token such as `<|eot_id|>`.
  Without that, Ollama reads such a token as a real one: with `llama3.2` in Ollama 0.40.14, 20 copies of `<|eot_id|>` in a message
  made the prompt 100 tokens shorter than 20 copies of `(|eot_id|)`, which it reads as plain text.
- **The model stays local:** the address is fixed in the code, and nothing can change it. The app accepts one named, installed model, in the exact version that
  was measured. Otherwise it doesn't start: it has to call `require_model()` first, which says what is wrong. The same check runs before
  every email. If the model changes or stops later, emails stay in the inbox and wait. `scripts/watch.py` shows the outage.
- **Logs:** they hold the message id, the verdict and what became of the email, or a fixed text about an outage. The text of an error is never logged. Reasons are fixed text, so they can't quote an email.
- **Chat commands** are chosen from the user's own words, with no email text or model reason in the model's context.
  Code, not the model, writes the confirmation, showing the exact address and effect.
- **Chat page:** email and model text is shown as plain text, and the page loads nothing from the internet.
- **Other websites** can send requests to a page on this computer. The server listens on 127.0.0.1 only, checks `Host` and
  `Origin`, needs a secret for every request that reads or changes data, and never changes anything on a GET.
- **Reading Gmail:** the app asks for `gmail.messages.readonly`, or for `gmail.readonly` if the user chooses that. The code has no other,
  and refuses a sign-in that grants anything else, so Google itself stops any change. Only GET requests for the message list, one message
  and the history can go to Gmail. The addresses are fixed in the code, certificates are checked against the system's own list, and proxies and
  redirects aren't used.
- **Signing in:** the browser comes back to a free port on 127.0.0.1. Only one answer with the right `state` counts, and the code in it is
  useless without the PKCE secret. The page it gets is fixed text.
- **Google secrets:** the client file and the token are in `~/Library/Application Support/inbox-guard`, which only the user can open. Files
  that others can read are made private, and links or another user's files are refused. The access token is only in memory. Errors are fixed
  text, and nothing prints a secret.
- **Changing Gmail (not built):** the documented permission for labelling, `gmail.modify`, also allows sending and moving to trash. Google's
  API description lists narrower ones, such as `gmail.messages.modify`, which phase 3 tries first. Either way, the mailbox
  code refuses any label outside a fixed list, above all `TRASH` and `SPAM`.
- **Watch-only is the default.** Moving mail has to be switched on with one exact value in the database. Anything else, or an error
  while reading it, means watch-only. It is read again for each email. No command writes it yet.

## Large emails

The lists and header signals read at most 200,000 bytes of headers (`MAX_HEADERS`). The largest header section in the tuning set has
36,808. A long body doesn't count. Above the limit:

- **Nobody is kept.** The part that wasn't read could hold a second From, so there is no established sender.
- **The block list still applies** to the headers that were read whole. The one that the limit cuts is left out, because half an
  address can be somebody else's. A blocked sender whose From comes after the limit is missed.
- **Header signals have no opinion.** The part that wasn't read could show that the email is a reply.

Then the model step decides as usual. It also reads the first 200,000 bytes of headers, so it misses a sign of a reply after them.

Without the limit, a 25 MB email took these two steps up to about a minute on the user's busy Mac. Tiny headers took 11 seconds, and a huge
From full of brackets or quotes took longest. Now the slowest email found takes 0.8 seconds. It is a From full of long
international domains, which are slow to convert to their ASCII form, so each part of a domain is converted once per email. No shape was
found for which the time grows faster than the size of the headers.

The Gmail client accepts replies of up to 100 MB, which fits the 70 MB that Google documents as the largest received email. A larger one
gives an error for that message, and it has to stay in the inbox.

## Gmail's sender check

A keep or written-to match trusts the `Authentication-Results` header that Gmail adds. The code expects a format taken from the RFCs
and from memory, not from real mail. **Until phase 3 has checked these points on real mail, by counts only, a keep match must not be
relied on:**

- Gmail always adds the header, above everything the sender wrote. This includes imported, fetched, forwarded and Gmail-to-Gmail mail.
- What happens to an email whose first line is folded. It could continue Gmail's header and add a result to it.
- How odd envelope senders and DKIM identities are quoted. Without quotes, they could add a result too.
- Whether the comment after an ARC result contains "dmarc", and in which form. Also how the domains in it are quoted, as a ")" in one
  could end the comment early.
- What Gmail writes when a domain has no DMARC record. All three attacks above need a header without a DMARC result.
- Which results Gmail writes, in which order, and whether any can repeat or come after `dmarc`.
- How long or odd values are shortened, escaped or dropped, and whether the SPF comment and `smtp.mailfrom` always agree.
- What Gmail does with mail that holds a bare carriage return or a null byte. With bare CR line endings, a From line in the body, or a
  From continued after CR LF CR, can be read differently here than by Gmail.
- Which From Gmail checks if there are several, or if it is malformed.
- Whether the API returns the headers in their original order, with their original bytes.
- Whether `header.from` can be the parent of the From domain. The code requires the same domain.

Normal mail can't show how hostile values are written, so this also needs a few made-up test emails, sent by hand.

Three tests hold the attacks: the folded first line, the DKIM identity and the ARC domain. They are marked as expected failures until
this is settled. Once the real order is known, decide whether to require at most one ARC and one SPF result, and `dmarc` only after
`spf`.

Even a real pass proves the domain, not the person. Anyone who can send as another user of that domain passes too.
