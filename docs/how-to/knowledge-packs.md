# Knowledge packs: send a knowledge base as a file

A pack is one signed file (`.pkpack`) holding a knowledge base's documents,
passages, headings and meaning vectors. Whoever opens it gets an ordinary
knowledge base: search, Ask, the graph and every other page work on it.

A pack is a file. Once it has left, it cannot be recalled.

To let someone ask it without sending a copy, [serve it](serve-a-knowledge-base.md).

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

The *served* column applies when you [serve a knowledge base](serve-a-knowledge-base.md).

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

### Copy, mount or subscribe

| | You may edit it | It follows the publisher | Use it for |
|---|---|---|---|
| **Copy** | yes | no | a starting point of your own |
| **Mount** | no | no | reference material, exactly as published |
| **Subscribe** | no | yes | the same, kept up to date |

Mount and subscribe need a *published* pack (below) for updates. In all three
your notes, watches and verified answers are yours. In a mount they sit beside
the pack and survive every update. When a passage under one changes, the
knowledge base shows **needs review** and lists the note.

A write to a mounted pack is refused with `READ_ONLY_PACK`. To edit it, open the
same pack again as a copy.

A subscription can have an end date. The preview shows it before you open, and
the knowledge base says so 14 days ahead. Then it either keeps the last version
without updates or closes, as the publisher chose. Your notes stay either way.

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

A mount or subscription may instead **keep the pack's own model**
(`index: "pack"`), when this region can run that model. Its vectors then stay in
an index of their own and never mix with yours. A question reaches at most
three models; further parts answer by keyword and graph.

## Publish, and follow updates

**To publish**, open *Export pack* and use **Publish it for subscribers**
(`POST /knowledge-bases/{kb}/publish`, MCP `manage_knowledge_base` with
`action="publish"`). Each later publish makes the next version and an update
file holding only what changed. If nothing changed, no version is made.

**To reach subscribers**, either send them each file, or put the channel folder
the dialog names (`/exports/packs/channel/<series>`) on any https web server and
give them its address. Copy the folder again at least once a week: the signed
`latest.json` in it is renewed daily and expires after 7 days.

**Following** needs nothing from you: a subscriber checks every hour, or every five
minutes inside one region. It:

- keeps the old version answering until the new one is downloaded, verified and
  ready, and then switches in one step. If anything fails, the old version stays
  and the update is tried again;
- takes missed versions in order, or the whole pack when that is smaller;
- is never moved to an older version by its publisher;
- goes back with one action (*Use this version*, `rollback`). The last three
  versions are kept. A version you stepped back from is not offered again.

Set **When I choose** (`updates: "manual"`) to approve each version.

**Kept questions.** `PATCH /knowledge-bases/{kb}/versions` takes `questions`,
each with the documents it should find. If a new version finds over 5 points
fewer, it is held (**update held**) until you take it with `accept_worse`. Your
watched questions count as kept questions.

### Withdraw a document everywhere

Deleting a document removes it from the next version. **Withdraw it everywhere**
(`POST /knowledge-bases/{kb}/redact`, `action="redact"`) removes it from every
version you published and publishes a new one at once. Each subscriber applies
it when it next connects, even with manual updates: the text leaves every kept
version, document history, saved snapshots, reused answers and guides, and a
rollback does not bring it back. If they published the pack onward, it
passes on from there. A copy someone opened as their own is out of reach.

### Your signing key

`POST /knowledge-bases/packs/keys/recovery` makes a recovery key and shows it
once; keep it offline. `POST /knowledge-bases/packs/keys/rotate` changes the
signing key. The old key introduces the new one, so subscribers follow without
doing anything. If the old key leaked, rotate with `withdraw: true` and the
recovery key. Without either, subscribers stop at the version they have
(`PACK_KEY_WITHDRAWN`) until an Admin there trusts the new key.

### What the status says

| Status | Meaning |
|---|---|
| update ready | A new version waits for you |
| catching up | It is updating by itself |
| updating, update waiting | In progress, or it failed and will be tried again |
| update held | The new version answers your kept questions worse |
| needs review | A passage under one of your notes changed |
| can't confirm latest | The publisher's signed record is over 7 days old |
| stale | The publisher could not be reached for 7 days |
| key withdrawn | The signing key changed without proof |
| redaction applied | A withdrawn document was removed |
| ending soon, ended | The subscription's end date |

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
- A part that is unavailable is named to you and left out. In a published
  pack it keeps the section it last sent, so subscribers lose nothing.
- Files your selection no longer picks, though they still exist, stop the next
  version (`PACK_NEEDS_REVIEW`) until you confirm.
- A part whose owner withdraws goes with the next version. The others are not
  touched, and only changed parts are sent.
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
| `PACK_MODE_UNAVAILABLE` | Merge is not built yet | Open as a copy |
| `READ_ONLY_PACK` | A mounted pack cannot be edited | Open it as a copy |
| `PACK_NEEDS_REVIEW` | The selection dropped files that still exist | Check it, then publish with `confirm` |
| `PACK_KEY_WITHDRAWN` | The publisher's key was withdrawn | An Admin checks the new key |
| `PACK_FEED_UNREACHABLE` | The update address did not answer | Nothing: it is tried again |
| `PACK_NOT_FOLLOWED` | It is a copy, so it has no versions | Open it as a subscription |
| `NOTHING_TO_SHARE` | Every document stays | Change a source's setting |
| `TASK_NOT_SHAREABLE` | It is a temporary task | Save it first |
| `COMPOSITION_NEEDS_OWNER` | Made with the shared key | Build it signed in |
