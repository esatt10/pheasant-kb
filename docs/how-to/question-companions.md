# Question Companions pilot

Open Knowledge Builder, select a node and choose **What can this answer?**
Use the filter to narrow the visible questions. Expand a row to check its source
before using it. A question is a navigation aid. Only the cited passage can
support a claim.

## What gets published

The first rules recognize a small English grammar, including explicit defaults
and definitions. For example, a complete line reading “Queue timeout defaults
to 10 minutes.” supports “What is the default value of Queue timeout?” A line
that only mentions queue timeout produces nothing. The rules preserve the
literal value and unit. Conflicting values for the same subject and operation
in the inspected text cause abstention.

Locators use half-open UTF-8 byte ranges in the indexed chunk. They are not
offsets into an uploaded PDF. A machine check neither establishes that the
source is correct nor qualifies a record for training.

## How to check a deployment

1. Upload a Markdown file containing the example line as its own paragraph.
2. Confirm normal search can find the file. The indexer or standalone server
   reconciles companion records independently, so the initial state can be
   `pending`. An API replica alone does not run the worker.
3. Select the file in Builder. Check the cited text, byte range and answer.
4. Change 10 to 20 in the source and sync. The old revision must disappear
   from current reads. A cursor from the previous result set requires a refresh.
5. Exclude the file from the selection and repeat the scoped request. The
   excluded question and its evidence must be absent.

The [MCP reference](../mcp_tools.md) describes the shared read operations.
The PostgreSQL projection can be rebuilt from current artifacts and searchable
chunks. It does not preserve old source bytes. An unchanged input skips generation.

## Limits

The worker considers at most 256 chunks per file and 32 published rows per pass.
Oversized inputs may show `budget_deferred` with partial results. A file can
also be `unsupported`, `failed`, `ready` or `no_supported_questions`.
There is no model fallback, automatic training or change to Ask ranking.
The pilot does not provide historical replay, a curator workflow, a code or
live-provider adapter, an OKF bundle or dataset export. Large-scope latency,
retrieval lift and human-judged precision have not been established.
