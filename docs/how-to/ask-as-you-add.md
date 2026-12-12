# Ask as you add

Add a file and ask about it in the same breath, without waiting for the sync.

## What happens

1. **Add.** The chat's **+** (or `POST /assistant/attachments`, or MCP
   `submit_documents`) lands the files through the ordinary submission path:
   receipts, the corpus denylist, the `uploads` (or `submissions`) source, and
   a sync started at once. Nothing new is stored on the side.
2. **Ask.** The next question carries the receipt ids as `attachments`. A file
   the index does not hold yet is read now with the indexing pipeline's own
   parser (`pipeline.parse_file`), and its best passages for the question are
   picked the way an excerpted document's are (`question_anchors`). They are
   cited like any passage, marked `origin: "attachment"` and labelled in the
   prompt as added just now, not yet indexed. Only the principal who submitted
   a file may attach it (`UNKNOWN_ATTACHMENT` otherwise, 404).
3. **Confirm.** While a file is not indexed the answer's `confirmation` is
   `pending`. The UI asks `POST /assistant/attachments/confirm` every few
   seconds; an agent asks the same question again with the same attachments.
   Once indexed, a search of the question in the attachments' sources that
   finds every cited file confirms the answer with no model call; otherwise
   the question is answered again from the index (`updated`).

A file over 10 MB, an image or audio file, or one the serving process cannot
read is not read now: it is answered once indexed, and the answer says so.

## Source guides

Each source has a guide, built without a model from what is indexed: its main
headings (from the taxonomy's sections, or Markdown `#` headings), the
entities its documents mention, and up to five questions such as "What does
handbook say about Expenses?". A question is kept only if a search scoped to
the source finds something for its subject.

- `describe_source` and `GET /sources/{name}/overview` carry it as `guide`.
- `GET /assistant/suggestions` opens the chat on starter questions from every
  guide, round-robin, in place of the fixed list.
- Every answer carries `suggestions`: up to three next questions from the
  guides of the sources it cited, read from stored guides with no search.

A guide is stored per knowledge base and source (`source_guides`), rebuilt
when the source's document count or last index time moves, and after each
sync by a consumer of the change feed that watched questions use
(`sync/change_feed.py`). Under `security.acl_enforced` a guide is built for
each caller from the documents they may read and never stored, so answers
carry no next questions there.
