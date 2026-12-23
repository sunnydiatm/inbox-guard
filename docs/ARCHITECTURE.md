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
  2. Header signals, such as failed sender checks and bulk-mail headers.
  3. A local Ollama model. If it is unsure, slow or unavailable, the email is kept.
- **Mailbox:** the only code that talks to Gmail. It can read, label, archive and undo, and has no function to delete or send.
- **Database:** a local SQLite file of decisions, lists and undo history, kept outside the repo.
- **Chat:** a web page served only to this computer. The model turns a request into one of a fixed set of commands, and code runs it.

## Safety

These are requirements for the phases that build each part, and each needs a test.

- **Hostile email:** the filter model gets no tools. Its reply must be a known label and a short reason, or it counts as unsure.
- **The model stays local:** the app accepts only an Ollama address on this computer and a named, installed model. Otherwise it doesn't start.
- **Logs:** they hold the message id and verdict only. The model's reason may quote an email, so it stays in the database.
- **Chat commands** are chosen from the user's own words, with no email text or model reason in the model's context.
  Code, not the model, writes the confirmation, showing the exact address and effect.
- **Chat page:** email and model text is shown as plain text, and the page loads nothing from the internet.
- **Other websites** can send requests to a page on this computer. The server listens on 127.0.0.1 only, checks `Host` and
  `Origin`, needs a secret for every request that reads or changes data, and never changes anything on a GET.
- **Gmail access:** the documented permission for labelling, `gmail.modify`, also allows sending and moving to trash. Google's
  API description lists narrower ones, such as `gmail.messages.modify`, which phase 3 tries first. Either way, the mailbox
  code refuses any label outside a fixed list, above all `TRASH` and `SPAM`.
- **Watch-only is the default.** Moving mail has to be switched on.

## Gmail's sender check

A keep or written-to match trusts the `Authentication-Results` header that Gmail adds. The code expects a format taken from the RFCs
and from memory, not from real mail. **Until phase 3 has checked these points on real mail, by counts only, a keep match must not be
relied on:**

- Gmail always adds the header, above everything the sender wrote. This includes imported, fetched, forwarded and Gmail-to-Gmail mail.
- What happens to an email whose first line is folded. It could continue Gmail's header and add a result to it.
- How odd envelope senders and DKIM identities are quoted. Without quotes, they could add a result too.
- What Gmail writes when a domain has no DMARC record. Both attacks above need a header without a DMARC result.
- Whether the comment after an ARC result contains "dmarc", and in which form. Also how the domains in it are quoted, as a ")" in one
  could end the comment early.
- Which From Gmail checks if there are several, or if it is malformed.
- Whether the API returns the headers in their original order, with their original bytes.
- Whether `header.from` can be the parent of the From domain. The code requires the same domain.

Two tests hold the first-line and DKIM attacks. They are marked as expected failures until this is settled.

Even a real pass proves the domain, not the person. Anyone who can send as another user of that domain passes too.
