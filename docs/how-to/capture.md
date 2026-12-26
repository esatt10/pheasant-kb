# Capture from anywhere

Capture saves a page you are reading, with your note and the passages you
highlighted, into a knowledge base on your region. Each save gets one
receipt, and the page is searchable soon after. The same save is available
from the browser extension, from the HTTP API, and from the MCP tools that
agents call. Trail (the passive side) is in [Trail](trail.md); the agent log
and the plugin are in [the research plugin](agent-research-plugin.md).

## Where it is, and how to start

**Captures and research** is one entry in the web app with three tabs:
Captures (`/captures`), [Trail](trail.md) (`/trail`), [AI history](ai-history.md) (`/ai-history`) and
[Agent research](agent-research-plugin.md) (`/agent-research`). Each address
opens its tab, and `?capture=<id>` opens Captures at that page.

**Get started**, at the top, is read from your own state: whether the extension
is signed in, whether you have saved a page, whether an agent has logged a
search, and whether your trail is on. Each step has the commands to copy, with
this region's address filled in, and example questions to try. It folds away
once you have used any of the three. A step this region cannot offer says *Off
here* and why. The same answer is `GET /capture-guide` and the MCP tool
`get_capture_guide`, so you can ask a connected agent "how do I use captures
here?" and it reads your state rather than guessing.

### Get the browser extension

There is no store listing. Build it from a checkout of this repository and load
it unpacked:

```bash
npm --prefix ui ci
node extensions/capture/browser/build.mjs
```

- Chrome or Edge: `chrome://extensions`, Developer mode, **Load unpacked**,
  `extensions/capture/browser/dist/chromium`.
- Firefox: `about:debugging`, **Load Temporary Add-on**,
  `extensions/capture/browser/dist/firefox/manifest.json`. It is gone when
  Firefox restarts.

Open it, enter the region's address and sign in. It signs in with Microsoft
Entra ID, so a region without `security.entra` cannot use it; save with an
agent's `capture_page` or `pheasant capture watch <folder>` there.

## Three ways in

| Route | Who uses it | What it sends |
|---|---|---|
| Browser extension (Chromium, Firefox) | you, from the page | the page's text, your note, highlights as `exact`, `prefix`, `suffix` |
| `POST /captures` (HTTP) | scripts, the UI | a URL plus `html`, `markdown` or `text`, optional `highlights` and `note` |
| MCP `capture_page`, `add_page` | agents | the same body; `add_page` is the "star this page" form |

Captures need a signed-in person. The shared operator token and service tokens
are refused with 401 `PERSON_SIGN_IN_REQUIRED`. A person is signed in with
Entra through the extension's OAuth flow, an MCP OAuth client, or a personal
key (see [security](../security.md#the-browser-extension-and-the-capture-routes)).

## What a save does

1. The body is checked. The origin must be one of the four above, a URL must
   be a web or file address, and each highlight needs its exact text; anything
   else is refused as an invalid request that names the reason.
2. The text is taken from `html` (cleaned by the same extractor as web sources),
   `markdown`, or `text`. A password field, a form's typed text and a
   `contenteditable` region are not read by the extension.
3. The content guard runs on the page, as it does on every write. A finding
   that must be masked is masked, and a block is refused with the guard's code
   and detector names (`CAP-PRIV-3`); the response is the guard's refusal, not
   a silent drop.
4. The capture is written as a document, one per URL per person per knowledge
   base, and its source is synced. Receipt-to-searchable depends on that sync
   running promptly; the O1 benchmark measures it rather than assuming it.
5. The response is one receipt: `capture_id`, `knowledge_base`, `source`,
   `path`, `origin`, `version`, `visibility`, `receipt` and `duplicate`. A retry
   of the same save returns the same receipt (`duplicate: true`) and stores
   nothing twice.

The document lives under the knowledge base's `captures` folder, grouped by
origin and host:

```
captures/<host>/<slug>-<hash10>.md     origin: capture (your saves)
added/<host>/...                        origin: added (stars, MCP add_page)
trail/<host>/...                        origin: trail (uploads from Trail)
agents/<host>/...                       origin: agent (what an agent read)
```

Each file has front matter (`url`, `title`, `captured_at`, `origin`, `note`)
and three sections: `## Note`, `## Highlights` (one `### Highlight n` each),
and `## Page`. Saving the same URL again writes a new version; highlights that
still anchor to the new text are kept, and the rest are reported as not
anchored rather than guessed.

## Highlights

A highlight is stored as its exact text with the words either side, so it can
be found again when the page changes. Search returns a highlight hit with
`origin`, `url`, `note`, `captured_at` and the highlight's `seq`, and the
answer cites it as your highlight. The UI labels such a passage "your
highlight" and opens the page with **Ask now**, which asks about that passage
in the workspace: it opens the Captures view on that capture (`/?capture=<id>`)
and asks about it.

## Private captures

A capture can be private: visible to you and nobody else, Admins included, in
the region's own database. Private needs forced row security, which is the
`storage.row_security: true` setting shipped on pheasant-kb. On a region where
it is off, `private` is refused with `PRIVATE_NEEDS_ROW_SECURITY` (409) rather
than enforced in the API. The rules are in
[security](../security.md#private-items-under-forced-row-security).

Where the knowledge base is shared, a Reader cannot write into it. A Reader can
capture into a private knowledge base they own (`owns_private_kb`), and the
default knowledge base is chosen per person with `PUT /me/default-knowledge-base`.

## Limits and what they say

- A knowledge base at its size limit answers 507 `KNOWLEDGE_BASE_FULL`, with a
  capacity request as the way out (`CAP-API-4`).
- Removing a capture (`DELETE /captures/{id}`) archives it: it leaves search,
  and it is not synced back, the same as any archived document.
- Making a capture private or shared again is `PATCH /captures/{id}` with
  `{"private": true|false}`, audited.

## Measured

`python -m pheasant_capture.benchmark --suite o1,search_scale,agent` measures
click to receipt (target 800 ms p95), receipt to searchable (30 s p95), search
p95 with 10,000 captures and 50,000 highlights, and star to receipt (500 ms
p95). Numbers are reported beside their targets; see
[the benchmarks](../../benchmarks/capture-benchmark.json) and the CI job
`capture-benchmarks`. The region suites need a region URL and a personal key.

## Stated gaps

- **The sign-in benchmark measures the rescue only with a personal key.**
  Without `--people-tokens` the suite reports `job_share`, `rescue_seconds` and
  `rescue_share` as not measured (`null`), because a browser job is read by a
  person, never by the shared token.
- **Firefox is not automated.** The Chromium build is tested in a real browser;
  the Firefox build is checked by hand.
- **Cloud sessions are not covered locally.** Claude Code cloud and Cowork
  cloud tasks need a region on public HTTPS; that is checked on Azure.
- **Entra is exercised against a fake issuer here.** Real tenant assignment,
  `allowed_roles` and `accountEnabled` through Graph are checked on Azure.

## Sync rescue: pages that need your browser

A web collection's sync records why each page could not be read
(`http_401`, `http_403`, `sign_in_page`, `script_shell`) in its sync event.
A change-feed consumer in the capture extension opens one **browser job** per
source and site for those pages, so every sign-in failure becomes a job.

- **Sources** shows *Needs your browser* with the page count. **Activity** shows
  one item per source under **Needs attention**. It is not running work and is
  not counted as active. It says why the pages could not be read and offers
  three ways out: read them with your browser, upload them as files, or drop
  them from the source.
- **Dismiss** sets one site or the whole source aside, for people who can manage
  sources. A set-aside site is not asked for again on the next sync; a page that
  was not in it is. An item nobody acts on sets itself aside after 14 days.
  **Ask again** on the Captures tab brings them back. Either way the count stays
  on the source's health (`health.rescue.unread`), because the pages are still
  missing from your answers.
- Rows recorded by an earlier version are cleaned up by the same pass, on the
  process that indexes, every 15 minutes: a page that is no longer listed, was
  read since, or belongs to a removed source leaves the item.
- The extension shows a badge and a **Review** button. It lists each site with
  its page count, the knowledge base and who can read it, and reads one site or
  all of them. Keep its tab open while it reads.
- *Read with my browser* asks for access to that one site
  (`optional_host_permissions`) on your click and removes it when the job ends.
  It fetches with GET only, to the job's pages, refuses a redirect to another
  host, keeps at most 4 pages in flight and renders script pages in one
  background tab at a time. Cookies never leave the browser: the manifest has
  no `cookies` permission and only page text is sent.
- The pages go up with a single-use token bound to you, the job and its page
  list, valid 30 minutes (`POST /browser-jobs/{id}/token`, then
  `/browser-jobs/{id}/items` or one ZIP with a `manifest.json` to
  `/browser-jobs/{id}/archive`). Any other URL is refused.
- Rescued text is served to the next sync before the site is fetched, so it
  goes through the ordinary pipeline, checkpoint and content guard, and an
  incremental sync afterwards equals a full one. In a shared knowledge base the
  pages stay private to you until you check them
  (`POST /browser-jobs/{id}/check`). Every job is audited.
- Source health then reads, for example, "34 of 36 pages read by Evan's browser
  at 22:15".
- Agents see jobs through MCP `list_browser_jobs` and `describe_browser_job`
  (agent profile); no tool can fulfil one.
