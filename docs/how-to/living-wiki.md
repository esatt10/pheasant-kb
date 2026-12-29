# The living wiki

Each knowledge base can keep a wiki: one page for each of its main subjects,
written from its documents, with a source behind every sentence. When a
document changes, the sentences that rest on it are marked at once and
rewritten soon after.

Open **More → Wiki** in a knowledge base.

## What gets a page

- Names that at least three documents mention (`wiki.min_documents`), most
  connected first
- Concept types an [OKF bundle](okf-bundles.md) declares
- Subjects people ask about often
- Anything a steward pins

A company that [company research](../../extensions/gtm/README.md) tracks keeps its GTM
page. The wiki links to it and does not write a second one.

## Reading a page

A page has a short definition, sections, its sources, related pages and **What
changed**. Press a number to open the cited passage. A sentence with no mark is
backed by its documents. The other marks are:

| Mark | Meaning |
|---|---|
| source changed | A document it rests on changed since it was written |
| partly backed | Its documents state only part of it |
| not backed | Its documents do not say it |
| added by a person | A steward wrote it without a document |

You see only what you may open. A sentence whose documents are closed to you is
left out, and the page says how many were.

**Watch** a page to hear when it changes. In Ask, start with `@wiki` to answer
from the wiki's pages alone. A search that finds a page marks it as a wiki page
and shows the documents behind it. Clicking a name in an answer or in the graph
offers its page.

## Looking after it

A Contributor is a steward:

- **Edit** a sentence. It is checked against its documents when you save.
- **Undo last change**, any published version included.
- **Waiting for a steward** holds rewrites with a sentence that is not backed, or
  whose sources disagree. Readers keep the old version until you publish or drop
  the new one. Set `wiki.publishing` to `ask` to hold every rewrite.
- Pin, drop or leave a note for a subject, by asking the agent or with
  `PATCH /kb/{kb}/wiki/{slug}`. The choices leave with the export as `wiki.yaml`.

Your agent does all of this too: "What does the wiki say about margins?",
"Which pages are held?", "Publish the one on margins".

## What it costs

| Limit | Default |
|---|---|
| `wiki.first_build_limit` | $1 for the first build of each knowledge base, once |
| `wiki.monthly_limit` | $10 a month of upkeep for the workspace |
| `wiki.max_pages` | 200 pages |
| `wiki.new_pages_per_sync` | 10 pages |

Money is set aside before each model call. When a limit is reached nothing more
is called: sentences whose source changed still get their mark, by code. An Admin
sees what the remaining pages would cost under **Write missing pages** and can
start them. A sync that changes nothing a page cites makes no model call. One sync
with a thousand changes is one round of work, and the wiki's own writing never
starts another.

**Quality** shows what it cost, how many of its sentences are backed and how soon a page
is current after a sync.

The wiki does not use your scheduled tasks, or anybody's.

## Turning it off

An Admin turns the wiki off for the workspace or for one knowledge base in
**Admin → Knowledge → Wiki**, with `PUT /admin/settings`, or with MCP
`admin_settings`. Work stops before its next step and no page is shown anywhere:
the app, search, answers, MCP and exports. Pages, edits and notes are kept. Turned
on again, every page is compared with its sources before it is shown.

The owner of a private knowledge base can turn its wiki off and on, but not on
where an Admin turned it off. Admins see nothing of a private wiki, its titles
and counts included.

Deleting pages is an Admin's press on an exact list. They are held for
`agents.hold_days` (14) and can be brought back until then.

## For agents and scripts

| Do | MCP | HTTP |
|---|---|---|
| List or find pages | `list_wiki_pages` | `GET /kb/{kb}/wiki` |
| Read one | `read_wiki_page` | `GET /kb/{kb}/wiki/{slug}` |
| Everything a steward or Admin does | `manage_wiki` | `PATCH /kb/{kb}/wiki/{slug}`, `POST /kb/{kb}/wiki/compile` |
| Take it away as an OKF bundle | `manage_wiki` with `export` | `GET /kb/{kb}/wiki/export` |

`{kb}` is a knowledge base's name, or `-` for the one the request is in.
`explain_node` returns a name's page with its citations when there is one.

A build without `limit` only says how many pages and what they would cost.

### Over A2A, in packs and in exports

A published knowledge base's A2A card lists a `wiki` skill while it has pages. Send a message with
`metadata.skillId` set to `wiki`: with `page` you get that page, without it the list of pages,
narrowed by `query`. Your own agent's private address takes the same sentences as the chat, so
"pin the Harbor Ledger page" works there too, and a delete still waits for your press.

A [knowledge pack](knowledge-packs.md) carries the published pages whose every cited document is in
the pack, and its manifest says how many (`counts.wiki_pages`). A page that cites anything left
behind stays behind. The same rule holds for a [served knowledge base](serve-a-knowledge-base.md):
a page is only quoted when the grant covers every document it cites.

While the wiki is off, neither a pack nor `pheasant export parquet` holds its pages.
