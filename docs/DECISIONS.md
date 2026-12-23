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
| 2026-12-23 | The block list needs no sender check. A keep or written-to match needs one clear sender and a DMARC pass | Forging a blocked sender only gets an email filtered. Forging a trusted one would get it kept |
| 2026-12-23 | Addresses must match exactly, apart from case and outer space. An international domain is compared in its ASCII form, and accented letters in one standard form (NFC) | Dropping dots or plus tags would match addresses the user didn't list. DMARC results use the ASCII form |
| 2026-12-23 | A From header that is malformed, repeated or names several addresses has no established sender. An unquoted address or comma in the name counts as malformed | Mail programs disagree on whom such an email is from. Some real senders lose their keep match, and their mail goes on to the next steps |
| 2026-12-23 | The block list reads From more loosely than the keep list. It accepts old and malformed spellings, and if it is unclear which address is the sender, any of them can match | A blocked sender could otherwise get through by writing the address oddly. Nobody gets kept by the loose reading |
| 2026-12-23 | An address that is only in the display name isn't a sender, even for the block list. If a malformed From has an address in <...>, only those count | It isn't where the email is from, and mailing lists put other people's addresses there. An address counts from a quote or comment only if there is no other |
| 2026-12-23 | The DMARC result counts only in the topmost `Authentication-Results` header, from exactly `mx.google.com`, and only in the plain form Gmail writes. If "dmarc" appears there twice, there is no pass, except in the one comment right after an ARC result | A sender can add their own header below Gmail's. Gmail also repeats parts of the email in its header, where a sender could slip in a second result. Its ARC comment holds a DMARC result of its own, as far as we remember. Phase 3 checks that |
| 2026-12-23 | The domain in the DMARC result must be the same as the From domain, not just related to it | RFC 7489 defines it as the From domain. A mismatch only costs the special treatment |
| 2026-12-23 | A step of the filter returns nothing if it has no opinion. The first sure step wins, and if none is, the email is unsure and stays | "No opinion" from a list isn't the same as a model that looked and couldn't tell |
| 2026-12-23 | The lists step is tested with made-up mail and measured in the trial week, not on the public email | Public email has no owner whose lists could be used. Lists built from the labels would only measure the answers put in |
