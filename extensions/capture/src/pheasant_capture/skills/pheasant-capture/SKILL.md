---
name: pheasant-capture
description: Save pages an agent or person read into their knowledge base with capture_page or add_page, and find them again with list_captures.
---

# When someone asks how to use this

- Call `get_capture_guide()` first. It reads what this person has set up in this region.
- Tell them the first step in `steps` that is not `done` and has `available: true`, with its
  `commands` as given. Say in one sentence what they get from it.
- A step with `available: false` does not work in this region. Say why, from `state`, and do
  not walk them through it. There is no store listing for the browser extension.
- Offer the `questions` that are `ready`. `where: "ask"` is for the web app's Ask;
  `where: "agent"` is something to say to you.
- `unread_pages` are pages their sources could not read. They are not running work.

# Capturing pages

- `add_page(url, markdown)` keeps a page you read in the caller's default knowledge base.
  It returns one receipt; the same call again returns the same receipt.
- `capture_page(url, html|markdown|text, note, highlights)` keeps a page with a note and
  highlights (`{exact, prefix, suffix, note}`). Saving the same URL again updates the one
  document and keeps a version.
- Before relying on a capture, call `wait_for_visible` with its `visibility` token.
- `list_captures(url=...)` says whether a page is already kept; `get_capture` shows its
  highlights and versions.
- A refusal `CONTENT_GUARD_BLOCKED` names the detectors that matched; remove that content.
  `KNOWLEDGE_BASE_FULL` means the knowledge base is at its size limit.

# Reporting reads to the trail

- `trail_note(url or path, agent, task)` reports what you read. It passes four gates: the
  person's collector switch and never-collect sites (dropped before storage), the device,
  relevance to the knowledge base, gaps, watched and recent questions, and duplicates and the
  content guard. Relevant pages are kept as captures with origin `trail`.
- Every collector is off until the person switches it on with `trail_settings`.
- `list_trail`, `remove_from_trail` and `forget_trail` act on the caller's own trail only.
- `search_context(include_trail=true)` also searches the caller's trail items that were not
  kept; they carry `origin: "trail"` and `stored: false`.
