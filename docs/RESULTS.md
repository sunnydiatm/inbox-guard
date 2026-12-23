# Results

Each score comes from running a filter on labelled public email. **Good filtered** is the harmful mistake: a wanted email that would
have left the inbox. The target is at most 1 in 200, decided on the exact counts, not the rounded percentage. **Spam caught** is the
share of spam that would have left the inbox. An email the filter is **unsure** about stays in the inbox, and so does one where it
stops with an **error**. Both are counted separately. A score with any error isn't valid and never passes, because a filter that
fails on everything also filters no good email. It is still a fail if too many good emails were filtered. The
**95% range** shows how far the true rate could plausibly be from the measured one, so a pass on few emails proves little. It covers
chance only, not how much the public email differs from a real inbox. A dash means there was nothing to measure. Slow filters may be
scored on a **sample** from each source, which is labelled as one: read its rates source by source, because the bottom row is not
weighted to match the full set. Only spam can be sampled and still give a pass or fail, which needs every good email to be scored.

No scores yet.
