# Knowledge Builder

Build a knowledge base out of the ones you already have, the way you would draw a data model. Open **Knowledge Builder** in the navigation. Nothing is copied: what you build points at the original files and follows them.

## The workspace

Every knowledge base you can open is a card on the left. What you have built is on the right, one row for each knowledge base it draws from, beside an empty card for the next one.

- **Connect:** drag from the circle on a card to a built knowledge base or to the new one. That takes everything in it. Selecting the circle with the keyboard connects it too.
- **Move around:** the wheel zooms at the pointer, and holding the right mouse button pans. Drag a card to move it. **Fit** shows everything; **Arrange** puts the cards back in order. Positions and an unfinished draft are saved to you.
- **Open one:** double-click a card, or use the view list, to see one knowledge base and only what it connects to. **Workspace** goes back to everything.

## Choose folders and files

Select a knowledge base, or one of the rows inside a built one, and its files open on the left. **Choosing for** says which knowledge base the ticks change.

- Tick a source, folder or file to take it, and untick what should stay out.
- **Name** finds files as you type. `*` and `?` are wildcards, `**` crosses folders: `*.md`, `guides/**`. Words must all match; a comma means either.
- **Meaning** finds the files closest to what you describe. It needs an embedding model.
- With a search on, ticks apply to the matches only.
- Select a file to read it as it looks in the Sources taxonomy.

A whole knowledge base, a source or a folder stays live: files indexed there later join by themselves. Files you tick one at a time, and files picked from a search, stay as picked.

## Build, change, delete

Building, changing and deleting need the Contributor role. A Reader can still open and search one they already have, but not change or delete it. The optional [local account](local-account.md) is the one exception: it is a Reader that can build its own.

Select the new card, name it and choose **Build knowledge base**. It then appears wherever you choose a knowledge base. To change a built one, edit it in the same way and choose **Save changes**; **Undo changes** goes back to what is saved. **Delete** removes only what you built.

A name becomes 3 to 48 lowercase letters, numbers and dashes, and must not be in use. A built knowledge base belongs to the person who made it, and shows each reader's access as it is now. One built through the API from topics, or from another built knowledge base, still works; the Builder offers to turn it into a file list before you edit it.

## Use one

Ask, search, taxonomy and the graph work in a built knowledge base, and only see what it holds. The files it draws on are read-only there: they are synced and changed in the knowledge bases they come from.

What you save, upload or add in a built knowledge base stays in it. Reports, files and diagrams go to its own artifacts source (`launch~artifacts` for one named `launch`) and uploads to `launch~uploads`. A source that you or an agent adds there (a repository, a folder, web pages, a captured page, a GTM collection) is registered as `launch~<source>` and synced, scheduled, edited and removed like any other. All of it is searched and browsed with the rest, only you can open it, and nothing is added to the knowledge bases it draws from. Live sources are the exception: they are registered in the knowledge bases it draws from. If you build another knowledge base out of this one, they are not included. A name someone else's built knowledge base already uses gets a short suffix, such as `launch-1a2b3c4d~artifacts`.

Deleting a built knowledge base takes them with it. They are kept for the region's removal period first (`knowledge_bases.purge_grace_hours`), and building one with the same name in that time brings them back. Questions can't be watched from a built knowledge base; open the one the question is about.

On a phone the same choices are a list: pick what you are building at the top, walk the folders, then **Review and save**.

## API and MCP

`PHEASANT_FLUID_PILOT=0` on the API turns Knowledge Builder off, and what was built returns with it. Its MCP tools are listed only when the setting is exactly `1`.

| Method | Path | Does |
|---|---|---|
| GET | `/builder/models` | What you built: `id`, `revision` and `expression` |
| POST | `/scope-plans` | Checks a change and returns its files and a token |
| POST | `/scope-plans/{plan_id}/apply` | Saves it, with the same body and `preview_token` |
| DELETE | `/builder/models/{id}?expected=<revision>` | Deletes one; refused while another is built from it |

A new one is saved with an expected revision of `0`, a change with its current revision. The Builder writes ordered rules, where a later rule wins:

```json
{
  "changes": {
    "launch-plan": {
      "type": "union",
      "items": [{ "type": "rules", "rules": [
        { "include": true, "selector": { "type": "leaf", "kb": "engineering" } },
        { "include": false, "selector": { "type": "folder", "input": { "type": "leaf", "kb": "engineering" }, "source": "guides", "folder": "archive" } }
      ] }]
    }
  },
  "expected": { "launch-plan": 0 },
  "idempotency_key": "one-per-save"
}
```

At most 100 rules, and 1,000 files in one `files` selector. On the workspace MCP endpoint, `plan_composition`, `apply_composition` and `explain_composition` do the same with `composition_v1` enabled.
