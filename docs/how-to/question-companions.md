# Question Companions

Open Knowledge Builder, select a node and choose **What can this answer?**
Use the filter to narrow the visible questions. Expand a row to check its source
before using it. A question is a navigation aid. Only the cited passage can
support a claim.

## What gets published

The rules recognize a small English grammar, including explicit defaults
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

## Scope and progress

The standard Compose API enables the existing Builder workspace. On a custom
server set `PHEASANT_FLUID_PILOT=1` to register those routes. The name is the
existing switch for Builder. Standalone servers and indexers run the background
worker. The API checks access, the current document digest and each referenced
span before it returns questions. A changed selection invalidates a page cursor.

**This node** uses the authorized catalog selection. **In this draft** intersects
that node with the current composition. Live folder and taxonomy rules follow
membership changes. Exact selection follows the current revision of each
selected file. The inspector shows the evidence excerpt and can open the
current file. **Ask this** runs an inline scoped answer over that exact file
using `POST /compositions/ask` (which accepts either a saved `composition_id`
or a draft `expression`, plus an optional `target` intersection, matching MCP
`ask_composition` and `search_composition`). Unsaved draft asks do not persist
durable evidence receipts; saved compositions attach a receipt link.

The first pass considers at most 256 chunks and 32 rows per document.
`budget_deferred` can include partial results. **Request more** asks the worker
to continue. **Retry** rechecks the current document. Neither button modifies
the source. Jobs require `jobs.manage`. The other possible states are
`pending`, `unsupported`, `failed`, `ready` and `no_supported_questions`.
History records revision identifiers and transitions without retaining old
quotations. It cannot reconstruct deleted bytes.

Python extraction recognizes complete top-level function declarations with
line metadata. It parses the signature without running code. It skips ambiguous
declarations, vendor paths, and potentially sensitive defaults. Other languages
require a supported adapter. A short statement that matches no rule remains
available in normal search.

## Optional discovery and model enrichment

Use `POST /builder/packages` or workspace MCP `find_question_packages` with a
saved `composition_id`, `query` and `limit`. The ordinary ordered `results`
stay intact. `packages` groups passages by current file and revision. Enable
the secondary lane by listing origin KBs in `PHEASANT_QUESTION_SEARCH_KBS`
(comma-separated). Check `also_found_via_questions` for additional files.
The server tests the original query against source text before exposing a
route. The lane has at most eight candidates and a default 120 ms deadline
(`PHEASANT_QUESTION_FANOUT` and `PHEASANT_QUESTION_TIMEOUT_MS`).
Neither ranking nor Ask uses a generated answer as evidence.

`PHEASANT_LIVE_QUESTION_KBS` independently enables request-local navigation on
substantive live search results. Its pointers expire with the response. Use
the existing keep workflow to admit a live item under its own source policy.

Enrichment is model-free unless the operator mounts an approved policy file
and sets `PHEASANT_QUESTION_COMPANION_POLICY` in the worker process. The
[model policy example](../mcp_tools.md#builder-question-companions) describes
the allowlist, validation model and budget limits. No model is trained.

## Governed downloads

`POST /builder/question-exports` requires `security.manage`, a saved
`composition_id` and an explicit purpose of `okf`, `training` or `evaluation`.
The API process must have a read-only operator file at
`PHEASANT_COMPANION_RIGHTS_FILE`. The default denies all downloads.
The following example grants no rights until the operator replaces the
identifiers and records an actual review.

```json
{
  "version": 1,
  "revoked": [],
  "grants": [{
    "origin": "study",
    "source": "manuals",
    "artifact_id": "replace-with-exact-id",
    "source_digest": "replace-with-current-digest",
    "purpose": "okf",
    "approval_id": "review-001",
    "family": "primer",
    "domain": "education",
    "split_group": "primer-all-revisions",
    "license": "CC0-1.0",
    "privacy_reviewed": true,
    "retain": true,
    "redistribute": true
  }]
}
```

The OKF 0.3 projection groups question records by document and links the
Markdown index and JSONL attachments. The `Question Companion` type and
`x-pheasant-companion` field belong to Pheasant. Dataset ZIPs contain
`questions.jsonl` and a file-hash manifest. Each permission covers only the
specified purpose and revision. Keep original works and near-duplicate
clusters in a single split. An overlapping train/evaluation grant is refused.

Evaluation requires an `adjudicated_pairs` list in the grant. Each human
judgment names `id`, `label_revision`, `answer_revision`, `evidence_revision`
and `pair_digest`. The digest is SHA-256 over the UTF-8 JSON array containing
the exact question and minimal answer, with no insignificant whitespace or
ASCII escaping. Adding a grant's approval ID to `revoked` withholds future
downloads. Already downloaded copies require separate consumer-side removal.

## Verification limits

The implementation does not provide a historical source archive. Human
answerability judgments, large-scope latency, retrieval lift and end-to-end
model costs require a separate evaluation on the intended corpus and hardware.
