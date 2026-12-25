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
     than the other. Only a number above a fixed threshold filters. Anything else is no opinion, and so is a slow or unavailable
     model, or an email with little text.
     Replies, meaning any email with `In-Reply-To` or `References`, aren't sent to the model. The step can't keep an email either. The
     threshold was chosen on the tuning set.
- **Mailbox:** the only code that talks to Gmail. It can list, read, move out of the inbox and undo that, and has no function to
  delete or send. So far there is the interface (`mailbox.py`) and a fake for the tests, and no Gmail client.
- **Database:** a local SQLite file of decisions, lists and undo history, kept outside the repo in
  `~/Library/Application Support/inbox-guard/`. Only the user can read the folder and its files. A decision holds the message id,
  verdict, fixed reason and times. Only the lists hold addresses.
- **Chat:** a web page served only to this computer. The model turns a request into one of a fixed set of commands, and code runs it.

## One round of the guard

`Guard.check_mail()` in `guard.py` does one round. Nothing starts it yet. It lists the new messages and stores their ids together with
the place where the next listing goes on. Then it takes each unfinished message by itself:

1. Count the try.
2. Read the email, run the filter and record the decision. In watch-only mode, or if the verdict isn't "filter", it ends here.
3. Read the labels. If the user has moved or deleted the email meanwhile, leave it.
4. Record that the move starts, make it, and record that it is done.

Each message is judged to an end once. It is never judged again after that, also if it comes back into the inbox.

**If the program dies or the outcome of a move is unknown**, the next round reads the labels. An email with the app's label and
without `INBOX` was moved. Any other one is left where it is. The move isn't repeated, because the user may have put the email back
themselves. Only if the labels show right after an error that nothing happened does the email get another try. An undo works
as soon as a move was recorded as started, and a round finishes one that was interrupted.

**Errors:** an email gets 3 tries, one in each round, and then stays in the inbox for good. The first try can fail because of an
outage. A later one starts only after the mailbox and the model have both just answered, the model with a made-up text. If one of them
doesn't, the round ends, no try is counted, and the emails wait. New emails come before second tries, so one bad email holds up no other.
Finding out what became of an interrupted move or undo has no limit, but costs one attempt in each round.

**Undo** adds `INBOX` and removes the app's label, only for an email that the app moved, or tried to. It leaves the email where it is if the
app's label is gone, or if it is in the trash or in spam. A lock keeps an undo and a move from mixing, also between two programs.

## Safety

These are requirements for the phases that build each part, and each needs a test.

- **Hostile email:** the filter model gets no tools. It writes one letter, and only the
  probabilities of the two letters are used. If that letter isn't also the likeliest one, there is no opinion. Reasons are fixed text.
  It sees From, Subject and the readable body, cut to a fixed length and inside marks. Angle brackets in the email become round ones, so it can't write the end mark or a control token such as `<|eot_id|>`.
  Without that, Ollama reads such a token as a real one: with `llama3.2` in Ollama 0.40.14, 20 copies of `<|eot_id|>` in a message
  made the prompt 100 tokens shorter than 20 copies of `(|eot_id|)`, which it reads as plain text.
- **The model stays local:** the address is fixed in the code, and nothing can change it. The app accepts one named, installed model, in the exact version that
  was measured. Otherwise it doesn't start: it has to call `require_model()` first, which says what is wrong. The same check runs before
  every email. If the model changes or stops later, emails stay in the inbox and wait. `check_mail()` reports the outage, but nothing shows it to the user yet.
- **Logs:** they hold the message id, the verdict and what became of the email, or a fixed text about an outage. The text of an error is never logged. Reasons are fixed text, so they can't quote an email.
- **Chat commands** are chosen from the user's own words, with no email text or model reason in the model's context.
  Code, not the model, writes the confirmation, showing the exact address and effect.
- **Chat page:** email and model text is shown as plain text, and the page loads nothing from the internet.
- **Other websites** can send requests to a page on this computer. The server listens on 127.0.0.1 only, checks `Host` and
  `Origin`, needs a secret for every request that reads or changes data, and never changes anything on a GET.
- **Gmail access:** the documented permission for labelling, `gmail.modify`, also allows sending and moving to trash. Google's
  API description lists narrower ones, such as `gmail.messages.modify`, which phase 3 tries first. Either way, the mailbox
  code refuses any label outside a fixed list, above all `TRASH` and `SPAM`.
- **Watch-only is the default.** Moving mail has to be switched on with one exact value in the database. Anything else, or an error
  while reading it, means watch-only. It is read again for each email. No command writes it yet.

## Large emails

An email of 25 MB made of tiny headers takes the header reader about 14 seconds. The model step reads only the start of the headers, but
the lists and header signals read them all. Settle this before real mail is connected.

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
