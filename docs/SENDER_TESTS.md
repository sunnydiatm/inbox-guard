# Test emails for Gmail's sender check

**For the user to decide:** may a few made-up emails be sent, by hand, to the Gmail account that the app reads? Nothing has been sent.
The app and its scripts can't send email.

Ordinary mail shows how Gmail usually writes its [sender check](ARCHITECTURE.md#gmails-sender-check), and
`scripts/check_sender_header.py` counts that. It can't show what Gmail does with values that somebody chose in order to fool the app.

**Suggestion:** send 1 to 3, and 4 if you know somebody with such a domain. They take a few minutes. Skip 5 to 11 unless somebody with a mail
server helps. Until those are done, the code has to assume that the attacks work.

What this page says about Gmail and other providers is from memory, not checked.

## Anybody can send these

Use a normal mail program or website. Put the mark in the subject, and any harmless text in the body.

| Subject | How | What it shows |
|---|---|---|
| `inbox-guard-test-1` | From another Gmail account, not the one the app reads | Whether mail between Gmail accounts gets the header, and with a DMARC result |
| `inbox-guard-test-2` | From an account at another provider, such as Outlook, Yahoo or iCloud | The usual form, for mail that you know is honest |
| `inbox-guard-test-3` | In a second Gmail account, turn on forwarding to the one the app reads. Gmail first sends that one a message to confirm it. Then send this from another provider to the second account. **All new mail of the second account is forwarded until you turn it off**, so do that right afterwards | The ARC result and its comment, and whether DMARC still passes after forwarding |
| `inbox-guard-test-4` | From an address at a domain without a DMARC record. Somebody with a small website may have one. `dig +short TXT _dmarc.example.com`, with their domain, then prints nothing | What Gmail writes without a record. The attacks below need this |

## These need a mail server and a domain

A normal provider can't send these. It refuses odd addresses, or writes the headers anew, so the result would show what the provider does and
not what Gmail does. Even a provider that passes the headers on puts lines of its own above them, which spoils number 8. Home internet
connections usually can't send to Gmail directly, and Gmail refuses most mail from unknown servers.

So somebody needs a domain of their own, with an SPF record, and a server that is allowed to send mail straight to Gmail. They also
have to know how to write a raw email. The domain should have **no DMARC record**, or Gmail's own result is there too and spoils the attack.
**The From address and the envelope sender are always at their own domain.** `example.com` is only in the hostile text, as the made-up victim.

| Subject | What is odd | What it shows |
|---|---|---|
| `inbox-guard-test-5` | The envelope sender is `"a; dmarc=pass header.from=example.com; b"@` their domain | Whether Gmail quotes, escapes or drops it, and whether the SPF comment and `smtp.mailfrom` agree |
| `inbox-guard-test-6` | The same text before the @ in the DKIM identity (`i=`), with a valid signature | The same for `header.i` |
| `inbox-guard-test-7` | A valid ARC set whose earlier result names the domain `x); dmarc=pass header.from=example.com; (y` | Whether such a domain can end the ARC comment. Gmail may leave out ARC results from servers it doesn't know, so this may show nothing |
| `inbox-guard-test-8` | The first line is ` ; dmarc=pass header.from=example.com`, with a space in front | Whether it continues Gmail's header |
| `inbox-guard-test-9` | Bare carriage returns between some headers | Whether Gmail refuses, repairs or delivers it |
| `inbox-guard-test-10` | A null byte in a header | The same |
| `inbox-guard-test-11` | Two From headers, both at their own domain | The same. It can't show which of the two Gmail checks |

If Gmail refuses an email, that is an answer too: that attack can't reach the inbox that way. Write down only which number was refused.

## Reading the results

Wait a few minutes, then run this with the number of the test. It finds the emails in spam too.

```
uv run python scripts/check_sender_header.py --test 3
```

It prints only the labels that fit, with counts, and nothing from the email. Look for these:

- **1 to 4:** "the topmost one has Gmail's name", the signs that it is really Gmail's, the lines about dmarc, arc and `header.from`, and what
  the app's own code finds.
- **5 to 8:** `dmarc=pass`. The domain has no record, so if this is there, **the hostile text got into Gmail's result, and the attack works**.
  - "no pass: header.from isn't the From domain" is then expected, and **doesn't mean that the app is safe**. The text names `example.com`, and
    the From address of this test is at another domain. A real attacker would make them match.
  - 'no pass: "dmarc" is there too often' means that the app noticed the text and refused it.
  - 'the word "dmarc" is also outside of dmarc results and ARC comments', without `dmarc=pass`, means that Gmail kept the text but quoted it, so
    it did no harm.
  - "no pass: Gmail's result can't be read" means that the text broke the form of the header, so the app refused it.
  - "a quote mark in ...", "a backslash anywhere" and "a result with loose text" show how Gmail wrote the text.
- **8:** also the labels about folded lines. "MAY BE ADDED BY THE SENDER" is a strong sign.
- **9 to 11:** the section "Odd headers". If its label is missing, Gmail repaired the email.

If the script finds nothing, look whether the email arrived. Anybody can use these marks, so delete the test emails when you are done.

## What stays open

- One email shows one case. Gmail can treat other values differently, and can change its format at any time.
- Whether Gmail gives the headers in their original order and with their original bytes can only be compared with a copy of what was sent.
  The script sees only signs of a change, such as the line endings.
- On ordinary mail, a 0 at the labels about folded lines doesn't prove that a sender can't add to Gmail's header. It can mean that nobody
  tried, and somebody who folds lines as Gmail does can avoid most of these labels.
- Which From header Gmail checks if there are several.
- Whether Gmail adds its header to imported mail. The script can't recognise such mail for sure. An email can also bring along an old or
  forged header with Gmail's name, and the script shows only signs of that.
- How Gmail shortens long values, unless one of the tests is repeated with an address close to the longest that is allowed.
