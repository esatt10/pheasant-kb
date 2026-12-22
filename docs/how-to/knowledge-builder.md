# Knowledge Builder

Open **Knowledge Builder** in the left navigation. It uses the workspace catalog, independent of the KB open in Ask or Graph. Graph explores the current KB. Its two tabs are **Compose** and **Boards**; boards hold annotations and temporary tasks, and `/boards` opens that tab.

Knowledge Builder is on by default. `PHEASANT_FLUID_PILOT=0` on the API turns it off: its routes answer a JSON 404, the navigation entry goes, and the page says so. Saved compositions and boards stay in the database and return with it. Its MCP tools are listed only when the setting is exactly `1`. Compositions and boards belong to the person who made them, so a region without a sign-in asks for one first.

## Build from files

1. Open a knowledge base to see its sources. Expand a source and its folders, or choose **Taxonomy** to browse indexed heading paths. Files without an available heading tree use their source folders.
2. Select a file to inspect its authorized text preview. A preview can be truncated. The selection always refers to the whole file.
3. Drag a connector to the new knowledge base or press **+**. Connecting a source, folder or topic stores a live selector around that origin KB: later files under the selected folder, or under a selected taxonomy path, join when the composition is resolved again. Folder selectors match the selected directory and its descendants, not sibling paths. Taxonomy selectors match the selected heading path and descendants across authorized sources; files without indexed headings use their physical folder path. Selecting an individual file keeps an exact file selector. Check marks can exclude an item from a connected selector; the exclusion stays scoped to that selection. When a file appears under multiple topics it is counted once per origin KB.
4. Name the KB and choose **Review files**. Check the currently resolved file list and choose **Build KB**. The preview is checked again before the save. Newly indexed files appear in the built KB on its next resolution; they do not need to be selected and applied again.
5. Search the result in Builder. Use **Open a built KB** to reopen it, or **Use as a starting point** to create another selection.

This creates a private composition, not a copy of the files. It does not change the native KB registry, source ownership or permissions. Exact file links identify files by origin, document ID, source and path. Live source, folder and taxonomy selectors retain their scope and resolve against the current authorized catalog; after a source sync indexes a new descendant, it joins that composition automatically, while sibling folders remain outside it. Access is rechecked when resolving the composition. A moved or inaccessible file is no longer eligible at its old path, and a file excluded from a live selection remains excluded.

## API and MCP

The Fluid pilot must be enabled. A verified person is required to save compositions. Use the workspace endpoint with its permitted origins. A shared service credential does not establish a personal identity.

For HTTP, read the accessible KBs with `GET /knowledge-bases`. Use the explicit `X-Pheasant-Knowledge-Base` header for each origin’s `GET /documents`, `GET /taxonomy` and `GET /documents/content` requests. Send workspace plans without binding them to an unrelated active KB.

Use `POST /scope-plans` with an expected revision of zero for a new composition, a unique idempotency key and the following shape for each origin in a union. Replace example identifiers with the exact values returned by the authorized document catalog.

```json
{
  "type": "files",
  "input": { "type": "leaf", "kb": "engineering" },
  "files": [
    { "id": "document-id", "source": "guides", "path": "rollout/checklist.md" }
  ]
}
```

Each selector accepts up to 1,000 files. Large selections use multiple selectors. Send the same plan body with the returned token as `preview_token` to `POST /scope-plans/{plan_id}/apply`. Verify with `GET /scopes/{id}/explain`.

On the workspace MCP endpoint, explicitly select the allowed origins (for example, `/mcp/workspace?kb=engineering,delivery`). Pass the same expressions to `plan_composition`, then use `apply_composition` and `explain_composition` with `composition_v1` enabled. A workspace transport restriction remains part of the actor scope.
