# Switch the embedding model without a gap

Choose another model in **Admin → Answers and models → Models**, or call `PUT /models/embedding` or
MCP `select_embedding_model`. Search keeps answering from the current model
while the new index is built beside it.

1. The new index starts empty. Every indexed passage is embedded with the new
   model, a page at a time. No source is read again.
2. Documents added, changed or removed meanwhile are applied to both.
3. Before it takes over, the new index must hold every current passage and no
   removed one, at one vector width. If a check fails, the current model stays
   and Admin says why.
4. One database update makes the new index the serving one. Every process
   follows it. A question is embedded and searched with the same model
   throughout; two models are never mixed.
5. The earlier index is kept for `search.vector_store.keep_previous_hours`
   (72). Selecting the earlier model again reuses it and embeds only what
   changed since.

The cost is one embedding per passage, and disk for a second index until the
earlier one is removed.

`search.vector_store.side_by_side: false` restores the older behaviour, which
replaces the index in place and leaves semantic search partial meanwhile. A
knowledge base that has no index yet, or whose stored vectors do not match its
recorded model, also uses that path.
