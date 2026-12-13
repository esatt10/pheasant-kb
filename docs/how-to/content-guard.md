# Keep secrets and personal details out of search

The sensitive content guard checks every document as a sync commits it, after
it is parsed and before a chunk, a vector or a graph node exists. Whatever a
document came through (a folder, a repository, Drive, SharePoint, the drop
zone, `submit_documents`, web research, a saved artifact or GTM research), it
passes that one point, so search, answers, the graph, exports and the viewer
only ever see what the guard let through.

It is **on in pheasant-kb** and **off on the standalone table**, where every
payload stays byte-identical.

## What it looks for

| Category | Detectors | pheasant-kb default |
|---|---|---|
| `secrets` | private keys, AWS access and secret keys, Google API keys, GitHub, Slack, Stripe and OpenAI tokens, JWTs, a password inside a connection string, `password: …` style assignments | `mask` |
| `identifiers` | card numbers (Luhn-checked), IBANs (mod-97-checked), US SSNs, labelled passport, licence, national insurance and tax numbers, labelled bank account and routing numbers | `mask` |
| `contact` | email addresses, phone numbers | `allow` (recorded) |
| `personal` | a labelled date of birth, a labelled home address | `allow` (recorded) |
| `custom` | your own regular expressions (up to 20, 200 characters each) | `hold` |

Placeholders (`$TOKEN`, `<your-key>`, `changeme`, `xxxx`) and field names in
prose ("password: required") are not findings.

## What each action does

- `mask`: the value becomes `[masked:<detector>]` in the chunk text and
  headings. The document is searchable; the value is not, anywhere.
- `hold`: the document is kept out of the index until someone releases it
  (released documents are indexed masked).
- `block`: the same, and a submission that trips it is refused with
  `CONTENT_GUARD_BLOCKED` (403) naming the document and detector.
- `allow`: indexed as it is, with the finding recorded for review.

`secrets` and `identifiers` can never be `allow`, in any knowledge base, and
not for GTM either.

A finding records the detector, category, line, count and a salted hash of
the value. The value itself is stored nowhere, so the record of a leaked key
is not a second copy of it.

## The GTM exception

GTM company research needs company contact and outreach details. Its
connector declares the `business_contact` exception, so on GTM sources:

- company email addresses (not free-mail ones such as gmail.com) and phone
  numbers are kept as they are, whatever the knowledge base's `contact`
  action, and recorded with `exception: "gtm_business_contact"`;
- company addresses, locations, named contacts with their business roles and
  careers or press contacts are not something the guard treats as sensitive,
  so they are kept on every source;
- secrets and identifiers are masked exactly as everywhere else, and
  free-mail addresses follow the knowledge base's `contact` action.

The exception shows on the Admin page and in every finding it covered. An
Admin can turn it off for the whole workspace
(`business_contact_exception: false`); that change is audited as
`content_guard.exception_changed`.

## Change the policy

The policy is a per-knowledge-base setting like web research and answer
reuse: a workspace default, with overrides for a pooled knowledge base
(`enabled`, `actions`, `custom_patterns`, `disabled`). The GTM exception is
workspace-wide only.

- **UI:** Admin -> Content guard.
- **HTTP:** `GET`/`PUT /guard/policy`.
- **MCP:** `set_guard_policy` (with no `changes` it reads the policy).

Every change is in the audit trail (`content_guard.policy_changed`), and a
change that lets more through (turning the guard off, a weaker action, a
disabled detector, the exception back on) is recorded a second time as
`content_guard.weakened`.

## Review what it found

- **UI:** Admin -> Content guard lists the flagged documents; the file viewer
  shows a masked document's masked text and says so.
- **HTTP:** `GET /guard/findings`, `POST /guard/findings/resolve`.
- **MCP:** `list_sensitive_findings`, `resolve_finding`.

A flagged document can be **released** (a held one is indexed, masked),
**dismissed**, or **erased** (removed and kept out of every sync, like
Remove in the taxonomy view). Each decision is audited. Fixing the document at
its source clears its findings on the next sync.

A masked document's file is never served: `read_document` returns the masked
chunks (`content_origin: "masked"`), the raw download is refused, and a
source export carries the masked text.

## Documents indexed before the guard was on

`POST /guard/scan` (MCP `scan_for_sensitive_content`) records findings in
what is already indexed, from its stored text, and changes nothing. A `full`
sync then re-reads each source under the policy and masks what it finds.

## What it costs

The guard runs only on documents a sync actually reads: an unchanged file is
skipped by its hash before the guard sees it. Measured on 201 Markdown files
(3.6 MB of text), scanning runs at about 7 MB/s on one core, and a full sync
with offline stub embeddings took 6.1 s with the guard against 5.4 s without
(about 13%). With real embeddings, which dominate a sync's time, the share is
far smaller.
