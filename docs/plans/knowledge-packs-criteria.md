# Knowledge packs: acceptance criteria

The test list for `docs/plans/knowledge-packs.md`, after step 1 (the setting on each source, export, open and copy). `[x]` passes in the named test, `[~]` is partly met with the gap stated, `[ ]` is not met.

## API

- [x] **API-1** The export starts a job, and the list gives size, digest and signer. `test_packs::test_a_pack_opens_as_an_equal_knowledge_base`, `test_composed_packs::test_a_composition_leaves_as_its_files_with_a_section_for_each_part`.
- [~] **API-2** Inspect reads an upload or a pack already here. There is no registry reference yet. `test_pack_surfaces::test_both_surfaces_preview_inspect_and_open_alike`.
- [~] **API-3** `copy` works and fails closed on damage at three places in the file. `mount` and `merge` answer `PACK_MODE_UNAVAILABLE`. `test_packs::test_a_damaged_pack_writes_nothing`.
- [ ] **API-4** Step 2.

## MCP

- [~] **MCP-1** The three tools are on the full and workspace addresses. Update and rollback are step 2. `test_pack_surfaces::test_the_pack_tools_are_on_the_full_url_and_not_in_the_agent_profile`.
- [x] **MCP-2** An agent bound to one knowledge base exports only that one. `test_pack_surfaces::test_an_agent_bound_to_one_knowledge_base_exports_only_that_one`.
- [x] **MCP-3** The catalog stays under its byte ceiling and the agent profile gains no tool. Five existing descriptions were shortened to make room. `test_mcp_catalog_budget`.

## UI

- [~] **UI-1** Workspace has Open a pack and Export pack, and the Builder has Share. The subscribed badge is step 2. Walked in a browser, except the Builder's Share button.
- [~] **UI-2** The preview shows signer, model fit and what stays behind. Only one mode exists to choose. Walked in a browser.
- [~] **UI-3** Export and open are Activity rows. Progress counts documents, not bytes. Walked in a browser.
- [~] **UI-4** Open a pack and the source setting fit 375 px with no sideways scroll. The export dialog was seen only at desktop width. Light was checked on Sources only. Walked in a browser.

## Performance

- [ ] **PERF-1** Not measured.
- [ ] **PERF-2** Not measured. The export reads committed rows and takes no writer lock.
- [ ] **PERF-3** Not measured. The test compares search results on two small documents only.
- [ ] **PERF-4** Step 2.

## Extensions

- [ ] **EXT-1** No test packs a GTM collection yet.
- [x] **EXT-2** A saved report leaves only when every document it cites leaves. `test_packs::test_a_saved_report_leaves_only_with_what_it_cites`.
- [ ] **EXT-3** Not built. An extension's own tables never leave.

## Reuse and safety

- [~] **REUSE-1** Opening goes through knowledge base creation, source registration and the ordinary sync. Layers are Parquet written by the pack code, and there is no graph layer: the graph is rebuilt where the pack is opened. `test_packs::test_a_pack_opens_as_an_equal_knowledge_base`.
- [~] **REUSE-2** The guard reads every document that leaves, also when it is off for that knowledge base. No test puts a connection name or key beside a pack and looks for it. `test_packs::test_the_guard_reads_every_document_that_leaves`, `test_nothing_that_should_stay_is_in_the_file`.
- [ ] **REUSE-3** Step 2.
- [x] **REUSE-4** Keyword search answers at once and the vectors catch up. `test_packs::test_another_model_opens_text_first_and_catches_up`.

## Serving and security

- [ ] **SRV-1 to SRV-5** Steps 3 and 4. Only the setting on each source exists.
- [ ] **SEC-1 to SEC-12** Steps 3 and 4.

## Composed knowledge bases

- [~] **CMP-1** Export works over HTTP and MCP, and the opened copy is an ordinary knowledge base. Publishing and serving are later. `test_composed_packs`, `test_pack_surfaces::test_a_composition_is_exported_by_name_over_mcp`.
- [~] **CMP-2** Selected, allowed and agreed files are tested for folder, shared, own and duplicate parts, not for every mix. `test_composed_packs`.
- [~] **CMP-3** It answers, lists and exports as partial with a part missing. MCP is not tested for this. `test_composed_packs::test_an_unavailable_part_is_reported_and_never_a_deletion`.
- [ ] **CMP-4** Steps 2 and 3.
- [x] **CMP-5** A part with a named owner waits for that person, also when the shared key asks. `test_composed_packs::test_someone_elses_part_waits_for_its_owner`, `test_the_shared_key_cannot_ask_for_a_yes`.
- [ ] **CMP-6** Step 3.
- [~] **CMP-7** A missing part's name is not in the pack. Served answers are step 3. `test_composed_packs::test_an_unavailable_part_is_reported_and_never_a_deletion`.
- [ ] **CMP-8, CMP-9** Step 2 onward.
- [~] **CMP-10** Search, tables, entity cards and graph use the same files. The list is not yet compared with the pack in one test. `test_composed_reads_everywhere`.
- [~] **CMP-11** An excluded folder's name and text do not leave. Topic searches and group names are not tested. `test_composed_packs::test_nothing_about_an_unselected_file_leaves`.
- [x] **CMP-12** None of these is written to a pack. They are rebuilt from its documents. `test_packs::test_nothing_that_should_stay_is_in_the_file`.
- [ ] **CMP-13, CMP-14** Step 2.
- [ ] **CMP-15** Not tested.

## Embedding models

- [~] **EMB-1** The test sentences decide match or no match. One pack with four differing parts is not tested. `test_packs::test_another_model_opens_text_first_and_catches_up`.
- [~] **EMB-2** Keyword search answers first, tested over HTTP. Same test.
- [~] **EMB-3** Unmatched vectors are not offered to the index. No test inspects every search for it. Same test.
- [x] **EMB-4** Vectors already here for the same text are copied, not made again. `test_packs::test_a_workspace_without_a_model_opens_it_as_text`, `test_embedding_reuse`.
- [x] **EMB-5** It opens as text only and completes once a model is connected. `test_packs::test_a_workspace_without_a_model_opens_it_as_text`.
- [~] **EMB-6** Passages are shown first, and a refused embedding pauses and resumes. The price is not tested. `test_packs::test_another_model_opens_text_first_and_catches_up`.
- [~] **EMB-7** A part without vectors is not ranked down, tested on the ranking step alone. `test_pack_copies::test_a_part_without_vectors_is_not_ranked_down_for_it`.
- [x] **EMB-8** The exporter leaves out vectors that do not belong to their text. The opener checks 64 random passages of another company's pack too, and makes wrong vectors again. `test_packs::test_vectors_that_belong_to_other_text_are_made_again`.
- [ ] **EMB-9** Step 2.
- [~] **EMB-10** Coverage is on search and answers and shown in the UI. The no-names rule is step 3. `test_pack_copies::test_partial_meaning_search_is_said_with_the_results`.

## Edge cases

- [ ] **EDGE-1** Only the codes named above are tested on both surfaces.
- [~] **EDGE-2** An interrupted open stays hidden and resumes. Updates and merges are later. `test_packs::test_an_unfinished_open_is_hidden_and_resumes`.
- [ ] **EDGE-3, EDGE-5** Step 2.
- [x] **EDGE-4** The first sync after attaching a source removes nothing without a yes. `test_pack_copies::test_an_attached_source_removes_nothing_without_a_yes`.
- [ ] **EDGE-6** Not tested with the network off.
- [~] **EDGE-7** Saved artifacts are tested. GTM collections and captured pages are not. `test_packs::test_a_saved_report_leaves_only_with_what_it_cites`.

## Where the code differs from the page

- A pack holds no graph layer. The graph is rebuilt from the documents when it is opened.
- `mount` and `merge` are refused with `PACK_MODE_UNAVAILABLE`, a code the page does not list.
- `COMPOSITION_NOT_SAVED` is defined but nothing raises it: the server never sees an unsaved composition.
- The shared key can export a composition of parts nobody owns. It is refused with `COMPOSITION_NEEDS_OWNER` when a part has a named owner, because only a person can ask another person.
- Over MCP the export takes the knowledge base, preview, recipients and whether it may be passed on. The other options are HTTP only.
- Your own pack of an ordinary knowledge base may be packed again after opening it here. A pack from someone else, or of a composition, follows its terms.
