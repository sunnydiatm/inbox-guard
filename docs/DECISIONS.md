# Decisions

| Date | Decision | Why |
|---|---|---|
| 2026-12-23 | A background guard with a chat, not a chat alone | Spam arrives all day, and a chat only acts when asked |
| 2026-12-23 | A personal Gmail account first | The user's choice |
| 2026-12-23 | Agents may merge into `develop`. Only the user approves merges into `main` | The user's choice. Replaces an earlier rule that they review every merge |
| 2026-12-23 | Only a local model reads email | Email is private, and free hosted models may use what they are sent |
| 2026-12-23 | Label and archive, never delete | Losing a real email is worse than seeing spam |
| 2026-12-23 | Test on four public sources: SpamAssassin, Untroubled, Nazario and Apache mailing lists | The other good mail is from 2002 and most of the spam is recent. Without recent good mail, a filter could score well by telling old from new |
| 2026-12-23 | A score passes only if every good email was scored and the filter never stopped with an error. Spam may be sampled from each source | A sample can miss the few good emails that were filtered, and a filter that fails filters nothing. Spam is most of the test mail, and sampling it saves time with a slow model |
