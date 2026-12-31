# See how sources are used

**Sources**, *Usage* shows how often each source was found by a search, used in an answer, or
opened, for the last 7 to 365 days, with a chart by day. Open a source to see its documents, and a
document to see its log. An open document says how many answers used it. Ask the agent for *Most used
sources* or *How often is handbook used?*

- **Found:** in the results of a search.
- **Used in answers:** the answer cited it.
- **Opened:** someone read it here.

Each use is kept for a year with its time, surface and result position. Daily totals are kept for
good. You see your own questions in the log; a person who manages security sees everyone's. Only
documents you can open are listed.

Uses are written a moment after the fact, in the background, so they never slow a search. If the
process stops in that moment, those few uses are not counted.

The same through `GET /usage/sources` and MCP `get_source_usage`.
