# Trail: what you browsed, kept when it matters

Trail records what you read, and it keeps only what passes four gates. Nothing
is kept by default: every collector starts off. When you turn a collector on,
its events are checked against your rules and your schedule, the device, how
relevant the page is to your knowledge base, and a threshold; a page that
clears all four is uploaded into your knowledge base as `origin: trail`, and
the rest is kept only as a trail row you can read and remove.

It is the second tab of **Captures and research** in the web app (`/trail`).
To use it, switch on *Work folders on this computer* or *Pages my agents read*
under Passive collection. A work folder also needs the watcher running where the
folder is, with a personal key:

```bash
pip install -e . -e ./extensions/capture
PHEASANT_PERSONAL_KEY=... pheasant capture watch ./notes --trail --region https://kb.example.com
```

## Collectors

| Collector | Reports | Turned on by |
|---|---|---|
| `extension` | pages you visit in the browser. **The extension does not send these yet**, so this switch keeps nothing today | the settings |
| `folder` | files in folders you name (`pheasant capture watch <folder> --trail`) | the settings and the watcher |
| `agent` | what your agents searched and fetched (see the [plugin](agent-research-plugin.md)) | the settings |

## The four gates

1. **Rules.** A collector must be on, trail must not be paused (`paused`,
   `paused_until`), the time must fall in `schedule` (a daily `HH:MM` window),
   the address must be `http`, `https` or `file`, and the page must not match
   `never_collect` or a preset. The presets are `banking`, `health`, `mail`,
   `private` (localhost and internal names) and `sign_in` (login pages). They
   are on by default. Chat sites (`claude.ai`, `chatgpt.com`,
   `gemini.google.com`) are never collected; see [AI history](ai-history.md).
2. **Device.** The browser reports whether the page was kept on this device
   (for example a private window); a declined page stops here with
   `device:<reason>`.
3. **Relevance.** The page is compared with your knowledge base: how many
   documents are about it, the entities it names, a company it matches, your
   open gaps, your watched questions and recent questions. Each signal is a
   number from 0 to 1. Words are compared, and embeddings are used when an
   embedder is configured.
4. **Threshold.** A candidate scoring at or above `threshold` (default `0.35`)
   is uploaded; below it, the event stays a trail row and nothing is indexed.
   The page's score is the noisy-OR of its weighted signals: one minus the
   product of (one minus each signal's weight times its value), so several weak
   signals add up without any one of them deciding the outcome.

The decision and its reason are on every trail row, so "why was this not
kept" has an answer without reading the logs.

## Settings

Settings are per person and changed with `PUT /trail/settings`; they are
audited. Read them with `GET /trail/settings`.

| Setting | Default | Meaning |
|---|---|---|
| `collectors` | all `false` | which of `extension`, `folder`, `agent` report |
| `folders` | `[]` | folders the `folder` collector watches |
| `never_collect` | `[]` | host patterns never kept |
| `presets` | banking, health, mail, private, sign_in | named groups of host patterns |
| `schedule` | `null` | a daily window, `HH:MM` to `HH:MM` |
| `paused` / `paused_until` | `false` / `null` | pause now, or until a time |
| `retention_days` | `14` | trail rows older than this are pruned hourly |
| `threshold` | `0.35` | gate 4's score, between 0 and 1 |

Trail's settings are not in the region's configuration file: they belong to the
person who set them.

## Reading and removing

- `GET /trail` lists events with their signals and score; `GET /trail/sessions`
  groups them by session with the uploads in each.
- `POST /trail/{event_id}/remove` marks a row as noise. An upload it made is
  archived, not deleted.
- `DELETE /trail` forgets by site, time range, URL, or all of it. Forgetting
  removes the uploads it made, through the archive path.
- `POST /trail/note` records what an agent read, through the same four gates.

## Search and trail

A search can include trail (`include_trail` on `POST /search`). Trail hits are
an extra arm of the same search, not a separate list. A search with trail present must not
slow down: the benchmark `trail_scale` checks search p95 with 100,000 trail
events and 100,000 logged searches (targets: no more than 5% regression).

## Measured

`python -m pheasant_capture.benchmark --suite trail_scale,gates` measures trail
batch writes (50 ms p95 per request of 500 events), the gates' p95 per page
(300 ms), search before and after the load, and the lookup `prior_searches`
depends on (200 ms p95). The labelled two-week replay that scores the O5
targets (uploads still in place after seven days, uploads removed as not
work, hand-added pages trail had already uploaded) is in
`benchmarks/capture-replay-format.json`; run it with `--suite replay
--replay-labels <labels.jsonl> --replay-outcomes <outcomes.jsonl>`.

## Stated gaps

- The browser extension saves pages you choose; it does not report the pages you
  only browse. Work folders and agent reads are what fill the trail today.
- The labelled two-week replay does not exist yet. The scorer is built, so
  P-PERF-3 can be measured as soon as someone labels a fortnight of their own
  browsing; until then the O5 targets are not measured.
- Tidying time (O5) is a person's own timing and is not scored by the runner.
- GTM agent reads are not posted to trail yet; GTM's own search log has them.
