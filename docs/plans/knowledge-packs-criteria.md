# Knowledge packs: acceptance criteria

The test list for `docs/plans/knowledge-packs.md`, after step 3 (export, open, copy, mount, subscribe, update, roll back, redaction, and serving inside one region). `[x]` passes in the named test, `[~]` is partly met with the gap stated, `[ ]` is not met.

## API

- [x] **API-1** The export starts a job, and the list gives size, digest and signer. `test_packs::test_a_pack_opens_as_an_equal_knowledge_base`, `test_composed_packs::test_a_composition_leaves_as_its_files_with_a_section_for_each_part`.
- [~] **API-2** Inspect reads an upload or a pack already here. There is no registry reference yet. `test_pack_surfaces::test_both_surfaces_preview_inspect_and_open_alike`.
- [~] **API-3** `copy` and `mount` work and fail closed on damage. `merge` answers `PACK_MODE_UNAVAILABLE` until step 5. `test_packs::test_a_damaged_pack_writes_nothing`, `test_pack_updates::test_a_mount_is_read_only_and_shared_once`.
- [x] **API-4** Publish, update and rollback are jobs with a result. `test_pack_updates::test_an_update_sends_what_changed_and_switches_in_one_step`.

## MCP

- [x] **MCP-1** The three tools are on the full and workspace addresses, and `manage_knowledge_base` updates and rolls back. `test_pack_surfaces::test_the_pack_tools_are_on_the_full_url_and_not_in_the_agent_profile`, `test_pack_updates::test_the_agent_action_does_what_the_route_does`.
- [x] **MCP-2** An agent bound to one knowledge base exports only that one. `test_pack_surfaces::test_an_agent_bound_to_one_knowledge_base_exports_only_that_one`.
- [x] **MCP-3** The catalog stays under its byte ceiling and the agent profile gains no tool. Five existing descriptions were shortened to make room. `test_mcp_catalog_budget`.

## UI

- [~] **UI-1** Workspace has Open a pack, Export pack, Versions and the subscribed badge, and the Builder has Share. Walked in a browser, except the Builder's Share button.
- [x] **UI-2** The preview shows signer, terms, model fit and the three modes that exist. Walked in a browser.
- [~] **UI-3** Export, open, publish, update and rollback are Activity rows. Downloads count bytes; the other phases count documents. Walked in a browser.
- [~] **UI-4** Every pack dialog fits 375 px with no sideways scroll. Light was checked on Sources only. Walked in a browser.

## Performance

- [ ] **PERF-1** Not measured.
- [ ] **PERF-2** Not measured. The export reads committed rows and takes no writer lock.
- [ ] **PERF-3** Not measured. The test compares search results on two small documents only.
- [~] **PERF-4** An update holds only changed documents and is smaller than the pack. Not measured against the 5% limit; the file has a fixed cost of tens of KB, so a very small change will exceed it. `test_pack_updates::test_an_update_sends_what_changed_and_switches_in_one_step`.

- [~] **Added time for a served search (target: under 50 ms at p95 in the same region)** Measured on a laptop against PostgreSQL in Docker, 200 searches each way: 57 ms direct and 109 ms served at p95, so 52 ms added; 32 ms added at the median. Most of it is ten or so extra database round trips at about 3 ms each here. Not measured on a hosted region.

## Extensions

- [ ] **EXT-1** No test packs a GTM collection yet.
- [x] **EXT-2** A saved report leaves only when every document it cites leaves. `test_packs::test_a_saved_report_leaves_only_with_what_it_cites`.
- [ ] **EXT-3** Not built. An extension's own tables never leave.

## Reuse and safety

- [~] **REUSE-1** Opening goes through knowledge base creation, source registration and the ordinary sync. Layers are Parquet written by the pack code, and there is no graph layer: the graph is rebuilt where the pack is opened. `test_packs::test_a_pack_opens_as_an_equal_knowledge_base`.
- [~] **REUSE-2** The guard reads every document that leaves, also when it is off for that knowledge base. No test puts a connection name or key beside a pack and looks for it. `test_packs::test_the_guard_reads_every_document_that_leaves`, `test_nothing_that_should_stay_is_in_the_file`.
- [~] **REUSE-3** Each workspace has its own stored copy and its own rows. The row rules themselves are tested for knowledge bases, not again for a mount. `test_pack_updates::test_two_companies_never_share_a_stored_pack`.
- [x] **REUSE-4** Keyword search answers at once and the vectors catch up. `test_packs::test_another_model_opens_text_first_and_catches_up`.

## Serving and security

Measured in one region. Between regions is step 4.

- [x] **SRV-1** A grant is made, limited, confirmed, listed and ended over HTTP, MCP and the Workspace page. Confirming needs a signed-in person, so it has no MCP action. `test_serving::test_an_invitation_opens_nothing_until_a_person_confirms_the_company`, `test_serving_edges::test_an_agent_prepares_and_only_a_person_confirms`, `test_the_agent_tools_serve_list_and_end`.
- [x] **SRV-2** It is in the switcher and both lists, and answers the calls that exist today. `test_serving::test_four_operations_open_and_everything_else_is_refused`, `test_a_colleague_asks_under_their_own_name`.
- [~] **SRV-3** `origins` names the one that failed and the answer goes on, tested over HTTP. MCP returns the same payload; the UI shows "Without …" beside the answer. `test_serving::test_an_unreachable_part_never_fails_the_whole_answer`.
- [x] **SRV-4** `test_serving::test_a_new_source_is_not_served_until_it_is_added`.
- [x] **SRV-5** `test_serving::test_both_sides_record_one_crossing_without_the_words`.
- [x] **SEC-1** `test_serving::test_the_serving_path_imports_no_vault_connector_or_live_source`.
- [x] **SEC-2** `test_serving_composed::test_a_thousand_questions_reach_no_live_source_connector_or_secret`.
- [~] **SEC-3** Eleven other routes and every agent tool that takes a knowledge base refuse it. Not every route is tried; the rest are closed by one path list. `test_serving::test_four_operations_open_and_everything_else_is_refused`, `test_serving_edges::test_every_other_tool_refuses_a_served_knowledge_base`.
- [ ] **SEC-4** Step 4: there is no token yet.
- [~] **SEC-5** The limit holds in the database under a lock, and the owner is told at 80%. Not run against two replicas at once. `test_serving::test_the_limits_hold_and_say_when_they_reset`.
- [x] **SEC-6** `test_serving::test_a_passage_carries_the_allowed_fields_and_nothing_else`, `test_serving_edges::test_every_other_tool_refuses_a_served_knowledge_base` for errors.
- [~] **SEC-7** Links and images are taken out of served text and it reaches the prompt labelled as evidence. One injected passage is tried, without a real model. `test_serving_edges::test_an_instruction_inside_a_passage_does_nothing`.
- [~] **SEC-8** Only the person's own words leave, once per turn, before any passage is read. No canary is planted in another knowledge base. `test_serving::test_only_words_of_the_question_leave_with_secrets_removed`.
- [x] **SEC-9** `test_serving_edges::test_served_questions_teach_neither_side`.
- [~] **SEC-10** A served knowledge base cannot be served on, alone or as a part. There is no hop count until step 4. `test_serving_composed::test_a_served_knowledge_base_is_a_part_and_goes_no_further`.
- [ ] **SEC-11** Step 4.
- [~] **SEC-12** Every serving test runs with row security on, and rows that were not granted never appear. Embeddings are off in these tests, so the vector index is not covered.

## Composed knowledge bases

- [~] **CMP-1** Export works over HTTP and MCP, and the opened copy is an ordinary knowledge base. Serving works over HTTP, not yet from the Knowledge Builder; MCP serving is tested on an ordinary knowledge base. `test_composed_packs`, `test_serving_composed::test_a_composition_is_served_whole_with_each_part_checked`.
- [~] **CMP-2** Selected, allowed and agreed files are tested for folder, shared, own and duplicate parts, not for every mix. `test_composed_packs`.
- [~] **CMP-3** It answers, lists and exports as partial with a part missing. MCP is not tested for this. `test_composed_packs::test_an_unavailable_part_is_reported_and_never_a_deletion`.
- [x] **CMP-4** A withdrawn part leaves with the next version and leaves served answers, and the others are untouched. `test_serving_composed::test_a_composition_is_served_whole_with_each_part_checked`, `test_composed_pack_updates::test_a_withdrawn_part_goes_with_the_next_version`.
- [x] **CMP-5** A part with a named owner waits for that person, also when the shared key asks. `test_composed_packs::test_someone_elses_part_waits_for_its_owner`, `test_the_shared_key_cannot_ask_for_a_yes`.
- [x] **CMP-6** Two compositions sharing a part draw on one limit. `test_serving_composed::test_two_compositions_draw_on_one_limit`.
- [~] **CMP-7** A waiting or withdrawn part is never mentioned in a served answer, and a missing part's name is not in the pack. A deleted part is not tested while served. `test_serving_composed::test_a_composition_is_served_whole_with_each_part_checked`, `test_composed_packs::test_an_unavailable_part_is_reported_and_never_a_deletion`.
- [x] **CMP-8** The text leaves every kept version, the rows, guides and update files. `test_composed_pack_updates::test_a_redaction_in_one_part_leaves_every_version`, `test_pack_updates::test_a_redaction_reaches_every_kept_version`.
- [ ] **CMP-9** The generated test over every kind of part waits for serve and merge.
- [~] **CMP-10** Search, tables, entity cards and graph use the same files. The list is not yet compared with the pack in one test. `test_composed_reads_everywhere`.
- [~] **CMP-11** An excluded folder's name and text do not leave. Topic searches and group names are not tested. `test_composed_packs::test_nothing_about_an_unselected_file_leaves`.
- [x] **CMP-12** None of these is written to a pack. They are rebuilt from its documents. `test_packs::test_nothing_that_should_stay_is_in_the_file`.
- [x] **CMP-13** An unavailable part keeps its section, and files no longer picked wait for a yes. `test_composed_pack_updates::test_an_unavailable_part_keeps_its_last_section`, `test_files_a_selection_stops_picking_wait_for_a_yes`.
- [~] **CMP-14** The licence and a redaction pass through three holders, tested with an ordinary pack in one region rather than a composed one across three companies. `test_pack_updates::test_a_redaction_passes_on_with_the_pack_through_each_holder`.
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
- [~] **EMB-9** A subscriber keeping the pack's model answers from the old index until the switch. When the region changes its own model, its index is still rebuilt in place, as before, so meaning search is thin until it finishes. `test_pack_updates::test_a_pack_can_keep_its_own_model`.
- [~] **EMB-10** Coverage is on search and answers and shown in the UI. A served answer reports it without part names, which no test covers. `test_pack_copies::test_partial_meaning_search_is_said_with_the_results`.

## Edge cases

- [~] **EDGE-1** Every update status and code has a route test, and one test compares MCP with HTTP. Not every row is run on both.
- [~] **EDGE-2** An interrupted open stays hidden and resumes; an update that fails in the switch leaves rows, graph and search as they were and completes later. Not killed at every step. `test_packs::test_an_unfinished_open_is_hidden_and_resumes`, `test_pack_updates::test_a_failed_switch_leaves_the_old_version_answering`.
- [x] **EDGE-3** `test_pack_updates::test_a_redaction_reaches_every_kept_version`. There are no companion files.
- [x] **EDGE-5** `test_composed_pack_updates::test_an_update_to_one_part_sends_that_part_only`.
- [x] **EDGE-4** The first sync after attaching a source removes nothing without a yes. `test_pack_copies::test_an_attached_source_removes_nothing_without_a_yes`.
- [~] **EDGE-6** With the feed unreachable a subscription keeps answering and says so. Not run with the whole network off. `test_pack_updates::test_a_static_folder_is_enough_and_offline_keeps_answering`.
- [~] **EDGE-7** Saved artifacts are tested. GTM collections and captured pages are not. `test_packs::test_a_saved_report_leaves_only_with_what_it_cites`.

## Where the code differs from the page

- A pack holds no graph layer. The graph is rebuilt from the documents when it is opened.
- Served questions do not use the graph: a graph hit has no place in the allowed fields.
- A served record may carry `part`, the label a composition's owner chose.
- The owner learns of the 80% mark in the grant list and the audit trail, not as a message.
- An answer that quotes a served knowledge base can be saved and drafted. Its quotes are checked again with the serving side, and one that changed is marked no longer provable. It never leaves in a pack or through a grant. `test_served_keeping.py`.
- An answer that asks a served knowledge base uses no web research and no live source.
- `merge` is refused with `PACK_MODE_UNAVAILABLE`, a code the page does not list.
- `COMPOSITION_NOT_SAVED` is defined but nothing raises it: the server never sees an unsaved composition.
- The shared key can export a composition of parts nobody owns. It is refused with `COMPOSITION_NEEDS_OWNER` when a part has a named owner, because only a person can ask another person.
- Over MCP the export takes the knowledge base, preview, recipients and whether it may be passed on. The other options are HTTP only.
- Your own pack of an ordinary knowledge base may be packed again after opening it here. A pack from someone else, or of a composition, follows its terms.
- `PACK_NEEDS_REVIEW`, `PACK_NOT_FOLLOWED` and `PACK_FEED_UNREACHABLE` are new codes the page does not list.
- "Make an editable copy" is opening the same pack again as a copy, not a button on the mount.
- Updates come from a static https folder or as files. There is no registry.
- Mounting the same pack twice in a workspace returns the one already there.
