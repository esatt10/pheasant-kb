# Team ready: sharing, team spaces, verified answers and an audit trail

Four features that let a team or a company use one region without anyone
seeing what they should not, and without a second permission system to keep
in step. Each is off or inert until used, and each reuses a mechanism the
region already had.

## Answers follow sharing in Drive and SharePoint

A Google Drive or OneDrive/SharePoint source records who each document is
shared with when it syncs (`security/acl.py`, `normalize_acl`): people, groups,
a whole domain ("anyone at company.com") and "anyone with the link". With
`security.acl.enabled`, search and answers keep back every document the asker
cannot open in that service, and say how many they kept back (`withheld`, a
count, never names), on `POST /search`, `POST /assistant/chat` and the MCP
tools alike.

- **Groups** come from the identity provider sync (`security.idp`), cached per
  person for 30 s so a search reads no table; a new sync is seen at once.
- **Sharing changes without edits** are picked up by
  `POST /sources/{name}/permissions/refresh` (MCP `refresh_source_permissions`,
  the Sources page's **Refresh sharing**). It reads sharing only and rewrites
  only the rows whose sharing moved: no text, chunks or vectors are touched.

Needs real credentials to try: the Drive `permissions` field and Microsoft
Graph's `/permissions` are read by the connectors, and are covered by tests
against recorded shapes, not a live tenant.

## Team spaces and source owners

A pooled knowledge base ([knowledge bases](knowledge-bases.md)) can be a team
space: set its visibility to `members` (Admin → Knowledge bases → Members, or
`PATCH /knowledge-bases/{kb}`) and add people by email, or a whole group as
`group:<name>` (`/knowledge-bases/{kb}/members`, MCP `manage_knowledge_base`):
a group's people are members while the identity provider's group sync or
`security.groups` says they are in it. Only its
members, its owner and the region's Admins can open it. Membership decides who
opens the space; sharing still decides which documents each member sees.

Every source has an **owner**, the person who added it unless handed on
(`PUT /sources/{name}/owner`, MCP `set_source_owner`, the Sources page's
**Change owner**). The owner is shown on `GET /sources` and `describe_source`.

**Sign-in with any OpenID Connect provider.** Put the provider's issuer URL
(`https://login.example.com/oauth2/default`) in `security.entra.tenant_id` and
the app's client id in `client_id`. The region reads the provider's discovery
document, signs people in with its endpoints and verifies tokens against its
keys and issuer. The sign-in button
names the provider (Google, Okta, Auth0 and others, or the issuer's host).
Tested against a local stand-in provider, not a real one.

## Several ways to sign in

One region can offer more than one button, such as Google and Microsoft:

```yaml
security:
  entra:
    enabled: true
    tenant_id: https://accounts.google.com
    client_id: <Google client id>
    delegated_access: true
    other_providers:
      - tenant_id: consumers            # personal Microsoft accounts (Outlook)
        client_id: <application id>
        client_secret_env: PHEASANT_MICROSOFT_CLIENT_SECRET
        role_assignments:
          "<object id>": Admin          # an operator admin who signs in this way
```

Register the Microsoft app for **personal Microsoft accounts only**, with a
**Web** redirect to `<public_url>/auth/callback`. For a company directory, put
its tenant id in place of `consumers`.

- Google and Microsoft ask which account to use every time.
- Access is granted for one provider. In Admin -> People and access, choose what
  the person signs in with, or leave it to be decided from the address
  (`gmail.com`, `outlook.com`, `hotmail.com`, `live.com`, `msn.com`). The same
  address from the other provider is a different person and stays out.
- Two accounts are two people: each has its own private knowledge bases, keys
  and history.
- It needs `delegated_access`, so an account nobody granted cannot sign in.
- Connected documents shared with "everyone in the organization" stay with the
  first provider's people.

## Verified answers

A watched question ([watched questions](watched-questions.md)) can be
**verified**: someone with `sources.manage` vouches for the current answer for
30, 90 or 180 days, or until its evidence changes (`POST /watches/{id}/verify`,
MCP `verify_answer`, **Verify** on the Watches page). The next time anyone asks
the same question the answer carries `verification` (who, until when, state)
and the chat shows "Verified by …".

When a document behind the answer changes, the watch's re-check marks it
`needs_recheck` and the verifier gets a notice. A verification never changes who
may read anything.

## Audit trail

Every grant, revocation, organization connected, source added or removed,
owner change, member change, verification, document removal or reinstatement,
model, price, control and setting change is one row in `audit_events`: who,
through which surface (`ui`, `api`, `mcp`), what, to what, and when. Writing
one is a single insert on the request path, nothing is read.

The table is append-only in the database (triggers refuse `UPDATE`, `DELETE`
and `TRUNCATE`, and come back on the next start if dropped). Admins read it in
Admin → Spending and records → Audit, `GET /audit` (filters: person, action or action prefix, entity,
knowledge base, surface, time) or MCP `list_audit_events`, and save it with
`GET /audit/export?format=csv|jsonl`. An extension records into the same trail
with `services.audit.record` and reads its own slice with `action_prefix`.

## Who added it, and who looks after it

Every indexed document records where it came from and who brought it in
(`sync/provenance.py`, written after a sync commits, never on its path):

- **Who added it and how** (set once: an upload, a sync, a page kept from an
  answer), and **who last synced it**.
- **What its system of origin says**: owners, creator, last editor, its
  address, and for a repository the commit. Drive, OneDrive/SharePoint and
  web pages supply what their APIs return. Ownership there is attribution; it
  grants nothing in the region.
- **Contributions**: an append-only record of each thing a person or the region
  did to a document. A contribution's id is a digest of what it says, so the
  same fact written twice (a retry, two processes) is one row.
- **Stewards**: the people the origin metadata says look after a source are
  *suggested* stewards until the source's owner or an Admin confirms or
  dismisses each one. A steward is who a question about the source is routed to.

Read it with `GET /sources/{name}/stewardship`, `GET /documents/stewardship`,
`GET /stewardship/suggestions` and `POST /stewardship/suggestions/{id}`
(`confirm` or `dismiss`), or MCP `stewardship` (`action`: `document`,
`source`, `suggestions`, `confirm`, `dismiss`); `describe_document` carries the
same block. Bounded so one sync cannot hold an indexer: a capped capture
buffer, batched writes with a time limit, and a healing pass that fills in any
document left without a record.

## Not built here

Viewing an answer as another person, streaming audit events to an OTLP
collector, a readiness probe that proves no withheld document leaks, and roles
inside a team space (everyone in it is a member).

## Offboarding

A disabled account loses access at once: an Admin disables a person (Admin ->
Access -> Disabled people, `POST /access/disabled`, MCP `offboarding`), the
identity provider marks them inactive (SCIM `active: false`), or their Entra
account is disabled or deleted (`security.entra.account_check_minutes`). Every
session, key and MCP token they hold is revoked. Sessions last 8 hours and end
after 60 idle minutes by default, and an Admin can shorten both. See
[Offboarding](../security.md#offboarding).

## Private knowledge bases and your default knowledge base

Each person has a **default knowledge base** (`GET`/`PUT /me/default-knowledge-base`,
MCP `default_knowledge_base`). Every upload route uses it when no knowledge base is
named; with none set, uploads land where they did before.

`private` is a fourth visibility, beside `owner`, `members` and `everyone`
(`PATCH /knowledge-bases/{id}`, `PUT /knowledge-bases/{id}/access`, MCP
`set_visibility`). A folder or one document can be private too
(`PATCH /documents/private`, or `set_visibility` with `target: folder|document`).
Private content is returned only to its owner. Admins see the knowledge base's name,
owner and lifecycle, never its content, and can suspend or delete it; the owner is
told and the change is audited.

It is enforced in PostgreSQL, not in the API: a restrictive `pheasant_private`
policy on every content table, `chunks_fts` and its partitions, and
`graph_nodes_fts`, admits a row whose `private_owner` is empty, matches the
session's `pheasant.principal`, or when `pheasant.system` is on. Requests always run
as `pheasant_app` with their principal and `pheasant.system` off; only the indexer,
the scheduler and migrations, which bind no request, set it on. No Admin role has a
bypass. `private` is refused (`PRIVATE_NEEDS_ROW_SECURITY`) unless
`storage.row_security` is on.

When the owner's account is disabled, their private knowledge bases are frozen and
removed after `knowledge_bases.private_retention_days` (30) by the lifecycle beat,
unless restored or shared first.
