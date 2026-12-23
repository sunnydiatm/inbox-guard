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
