# Knowledge packs: send a knowledge base as a file

A pack is one signed file (`.pkpack`) holding a knowledge base's documents,
passages, headings and meaning vectors. Whoever opens it gets an ordinary
knowledge base: search, Ask, the graph and every other page work on it.

A pack is a file. Once it has left, it cannot be recalled.

## Export

**Workspace > Export pack**, or **Share** on a knowledge base in Knowledge
Builder. The dialog first says what will leave and what stays, and why. Press
**Export pack**; it runs as a job, and the file is then listed under *Exported*.

- HTTP: `POST /knowledge-bases/{kb}/packs` (`{"preview": true}` only reports).
- MCP: `export_knowledge_base_pack` (reports unless `preview=false`).

An export reads one fixed snapshot, so a sync running at the same time does not
change it. A pack that did not finish has no signature and cannot be opened.
`PHEASANT_CREDENTIAL_KEY` must be set: it seals the region's signing key.

### What may leave

Each source has a setting, on the Sources page under *Sharing*
(`sources[].sharing`, `PUT /sources/{name}/sharing`). Its owner or an Admin
changes it.

| Source | In a pack | Served to another company |
|---|---|---|
| Folders, files, uploads, saved artifacts, public web pages, public repositories | yes | yes |
| Anything read through a sign-in, key or connection | no, until its owner allows it | yes, from the index |
| Live sources | never; the pack names them only | never |
| Opened from someone else's pack | only if its publisher allows it | the same |

The *served* column takes effect with serving, which is not built yet.

These always stay, whatever the setting:

- a document the [content guard](content-guard.md) holds; a masked one leaves masked,
- a private document, folder or knowledge base, unless its owner sends it encrypted,
- a document only named people may read (`PACK_ACL_UNMAPPED`),
- a saved answer or report that cites a document staying behind,
- credentials, connection names, folder paths, addresses behind a sign-in,
  reading trails and older versions of a document.

The other side is told only that a pack is partial, never what was left out.

### For one workspace only

Ask the other side for their **pack address** (*Open a pack > Your pack
address*, or `GET /knowledge-bases/packs/address`) and paste it into the export
dialog. The file is then encrypted, and only their region can open it. Private
documents leave only this way.

## Open

**Workspace > Open a pack**, or `POST /knowledge-bases/packs/inspect` then
`/knowledge-bases/packs/open`, or MCP `inspect_pack` then `open_pack`.

The preview shows the signer, contents, licence, and what preparing meaning
search costs. Nothing is added until you press **Open**. The first time you see
a signer, a signed-in Admin compares the fingerprint with the publisher and
trusts it once. An agent can prepare this but not confirm it.

### When the embedding model differs

The pack carries vectors for 16 fixed sentences. Opening embeds the same 16 here
and compares the result; the model's name is not trusted. For another company's
pack, 64 passages are checked as well.

- **Match:** the pack's vectors are used.
- **No match:** vectors you already hold for the same text are reused, and the
  rest are made with your model in the background. Keyword and graph search
  work at once. A spend limit pauses this and loses nothing.
- **No model here:** the knowledge base stays text only. Connect a model later
  and it completes by itself.

Until then, searches and answers carry `coverage`, and the answer shows *Partly
searched* or *Keyword search only*. A passage without a vector is not ranked
lower for lacking one.

## Keep a copy up to date

An opened source is **detached**: it does not know where its files live on your
side. On the Sources page give it a folder or web address, or call
`POST /sources/{name}/attach` or MCP `manage_knowledge_base` with
`action="attach_source"`.

If the first sync finds fewer documents than the pack held, nothing is removed.
The source shows **needs review** until you press *Remove the missing
documents* (`/attach/confirm`, `confirm_source`) or attach the right place.

## Composed knowledge bases

A composition leaves as its files, with a section for each part. The rules,
excluded names and topic searches that chose them never leave.

- Each part follows its own source's setting.
- A part that belongs to someone else waits for that person. *Ask their owners*
  sends the request; they answer on the Workspace page. One yes covers one
  recipient.
- What you added to the composition yourself is private to you, so it leaves
  encrypted only.
- A part that is unavailable is named to you and left out.
- With the region's shared key you can export a composition of your own parts,
  but not ask another owner: nobody is behind the request
  (`COMPOSITION_NEEDS_OWNER`).

## Refusals

| Code | Meaning | Next step |
|---|---|---|
| `PACK_UNVERIFIED` | Damaged or changed. Nothing was written | Get the file again |
| `PACK_SIGNER_UNKNOWN` | Signed by someone new | An Admin checks and trusts the signer |
| `PACK_NEEDS_UPGRADE` | Made by a newer pheasant | Update this region |
| `PACK_REFUSED` | Not a safe pack | Do not use it |
| `PACK_PRIVATE` | Private, or encrypted for someone else | Its owner exports it to your address |
| `PACK_ALREADY_OPEN` | The same pack is open here | Use that one, or open it again on purpose |
| `PACK_TOO_LARGE` | No room for it | Free space |
| `PACK_ACL_UNMAPPED` | Only named people may read it | The owner decides per document |
| `PACK_KEY_UNAVAILABLE` | `PHEASANT_CREDENTIAL_KEY` is not set | An operator sets it |
| `PACK_MODE_UNAVAILABLE` | Mount and merge are not built yet | Open as a copy |
| `NOTHING_TO_SHARE` | Every document stays | Change a source's setting |
| `TASK_NOT_SHAREABLE` | It is a temporary task | Save it first |
| `COMPOSITION_NEEDS_OWNER` | Made with the shared key | Build it signed in |
