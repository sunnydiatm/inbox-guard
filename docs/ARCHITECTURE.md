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
- **Mailbox:** the only code that talks to Gmail. It can read, label, archive and undo, and has no function to delete or send.
  Only the reading part is built:
  - `google_http.py` sends every request to Google, and refuses all but a short list.
  - `google_sign_in.py` signs in with the browser, keeps the two private files, renews the access and signs out.
  - `gmail.py` lists what was delivered to the inbox since the last time, and gives a message's exact bytes and its labels. It isn't connected
    to the filter yet. If Gmail doesn't have the history, it lists by the time of arrival and says so. That can include mail the user
    moved into the inbox, so the guard may record it but never move it.
- **Database:** a local SQLite file of decisions, lists and undo history, kept outside the repo.
- **Chat:** a web page served only to this computer. The model turns a request into one of a fixed set of commands, and code runs it.

## Safety

These are requirements for the phases that build each part, and each needs a test.

- **Hostile email:** the filter model gets no tools. It writes one letter, and only the
  probabilities of the two letters are used. If that letter isn't also the likeliest one, there is no opinion. Reasons are fixed text.
  It sees From, Subject and the readable body, cut to a fixed length and inside marks. Angle brackets in the email become round ones, so it can't write the end mark or a control token such as `<|eot_id|>`.
  Without that, Ollama reads such a token as a real one: with `llama3.2` in Ollama 0.40.14, 20 copies of `<|eot_id|>` in a message
  made the prompt 100 tokens shorter than 20 copies of `(|eot_id|)`, which it reads as plain text.
- **The model stays local:** the address is fixed in the code, and nothing can change it. The app accepts one named, installed model, in the exact version that
  was measured. Otherwise it doesn't start: it has to call `require_model()` first, which says what is wrong. The same check runs before
  every email. If the model changes or stops later, emails stay in the inbox. The app then has to show that too, which isn't built yet.
- **Logs:** they hold the message id and verdict only. Reasons are fixed text, so they can't quote an email.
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
- **Watch-only is the default.** Moving mail has to be switched on.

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
