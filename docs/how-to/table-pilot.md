# Local table pilot

The optional table pilot inspects currently authorized indexed CSV, TSV and
XLSX sheets from their retained, digest-verified bytes. It does
not fall back to reconstructed chunks for calculations. Sensitive content
that the active policy would mask, hold or block makes the table unavailable.
Files must fit the pilot's byte, row, column and output limits; XLSX formulas,
formatted numeric cells are refused rather than guessed. A workbook with
multiple sheets requires an exact sheet name; use the source viewer to find it.

With `PHEASANT_TABLES_PILOT=1` on the API, Sources has a Tables panel and
HTTP/MCP clients can list and describe tables. Questions support `count rows`,
`sum COLUMN` and `average COLUMN`, optionally followed by `where COLUMN =
VALUE` and up to four further `and COLUMN = VALUE` predicates. Explicit SQL
accepts only a single `SELECT count(*)`, `sum(COLUMN)` or `avg(COLUMN)` from
`data`, with up to five quoted equality filters joined by `AND`.
Anything else is refused. Decimal arithmetic supports at most 20 integer and
9 fractional digits. Averages carry their exact sum and count alongside a
38-digit decimal rendering. Numeric strings with ambiguous leading zeroes are
treated as text and are not summed.

Calculation needs the separate `table-worker` image and its dedicated Unix
socket at `/run/pheasant-tables/query.sock`. Keep it on a no-network container
with a read-only root, no source, credential or Docker mounts, limited memory
and processes, and a socket volume accessible only to the API and worker.
The worker starts one isolated child per request. It evaluates a fixed
structured operation using integer arithmetic scaled to nine decimal places.
It never receives user SQL. Blank numeric cells contribute to neither the sum
nor the average denominator. The child exits after replying, discarding its
data. Requests have a timeout and startup failures are retried at most three
times. If the worker is absent or refuses a request, calculation is unavailable.
Unsupported questions, unit conversions, extra predicates and tables exceeding
the 1 MB, 1,000-row, 32-column or complete-lineage output bounds are refused.

Each successful calculation records a private receipt with the indexed digest,
operation, result, matched row and column positions, and predicate cells. Receipt reads
recheck the person's current access, sensitive-content policy and retained
digest. The receipt is a current-cut proof, not a retained historical copy of
the source. A changed or unavailable source makes the receipt unavailable.

Open a matching row in Sources to inspect its cells. The API and MCP expose
the same values through the authorized response in `lineage[].cells[].value`.

## SQL mode, Webset tables and fast loading

The Tables panel has a *Question* mode and a *SQL over data* mode. Tables synced from an Exa Webset show a Webset pill and are listed by `list_tables` with origin `exa_webset`; each result row's lineage opens the item document (**Open item**). Queries load each column into the in-memory DuckDB at once instead of row by row (identical answers; a 2,000 x 20 aggregate answers in under 300 ms), with external access still off. See [Exa](exa.md#7-query-webset-tables).
