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
  1. The user's keep and block lists, and people they have written to.
  2. Header signals, such as failed sender checks and bulk-mail headers.
  3. A local Ollama model. If it is unsure, slow or unavailable, the email is kept.
- **Mailbox:** the only code that talks to Gmail. It can read, label, archive and undo, and has no function to delete or send.
- **Database:** a local SQLite file of decisions, lists and undo history.
- **Chat:** a web page served only to this computer. The model turns a request into one of a fixed set of commands, and code runs it.

## Safety

- **Hostile email:** the filter model gets no tools. Its reply must be a known label and a short reason, or it counts as unsure.
- **The chat shows email text too**, so that text is escaped on the page. Changes need the user's click, not only the model's reading of a message.
- **Gmail access:** the permission that allows labelling also technically allows sending and moving to trash. Google has no narrower one that covers this, so the limit is enforced in our code and by tests.
- **Watch-only is the default.** Moving mail has to be switched on.
