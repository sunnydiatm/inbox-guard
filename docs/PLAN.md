# Plan

Move unwanted email out of a personal Gmail inbox without being asked, and give its owner a chat to see, correct and undo what it did.

Gmail already catches most true spam. This targets what gets through: cold sales, unwanted promotions and scams.

Agents merge finished tasks into `develop`. At the end of each phase, the lead opens a pull request from `develop` to `main`, and
only the user approves it.

## Phase 1: Setup

- [x] Docs, agent definitions and project rules are in the repo
- [x] Tests and lint run on every pull request
- [x] One small change has gone through build, test, review and a merge into `develop`

## Phase 2: The filter

- [x] Public email datasets are chosen, with their licences and age noted, and split into tuning and final test sets
- [x] Keep and block lists, then header signals, then the model, each scored on its own and together on the tuning set
- [x] On the final test set, at most 1 in 200 good emails is filtered. The share of spam caught is reported
- [x] Emails that try to instruct the model can't change anything except their own label

## Phase 3: Gmail

- [ ] The narrowest Gmail permissions that work are found and used
- [ ] Gmail's sender-check header is verified on real mail, by counts only, before a keep-list match is trusted.
  [What to check](ARCHITECTURE.md#gmails-sender-check)
- [ ] **User:** approve sending a few made-up test emails to a Gmail account, to see how Gmail writes hostile values in that header.
  Normal mail can't show it. They are sent by hand, because the app itself never sends email
- [ ] It is checked on real mail, by counts only, that Gmail doesn't also report an ordinary delivery as `labelsAdded` with `INBOX`.
  Otherwise the listing of new mail would leave all of it out, without an error
- [ ] A huge email made of tiny headers can't hold up the filter ([the limit today](ARCHITECTURE.md#large-emails))
- [ ] Labelling and undo work against a fake mailbox
- [ ] **User:** create the Google sign-in credentials and approve access
- [ ] It runs on the real inbox in watch-only mode, where it records decisions and moves nothing

## Phase 4: The chat

- [ ] It answers "what did you filter today?", and "why?" for any one email
- [ ] It can keep or block a sender, and undo a move, after showing exactly what will change
- [ ] Requests from another website are refused
- [ ] Every command works in a real browser

## Phase 5: The trial

- [ ] One week in watch-only mode, with the user marking mistakes
- [ ] Whether a failed sender check is a safe signal is measured on real mail, by counts only
- [ ] **User:** decide whether to switch on moving mail

## Known limits

- It runs only while the computer is awake.
- The test spam is mostly recent, but the good personal mail is from 2002, and the recent good mail is all from mailing lists.
  Scores may not match a present-day inbox. The trial week is the real test.
- A small local model may judge poorly. If phase 2 misses its target, that is reported before any inbox is touched.
