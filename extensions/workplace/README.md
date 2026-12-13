# pheasant-workplace

@pheasant in Slack and Microsoft Teams: ask in a thread or a direct message and
get the region's answer with its citations, reply `save` to keep a thread in the
knowledge base, and receive watch and gap notices as messages.

Installed like any extension (`pip install ./extensions/workplace`, or
`PHEASANT_BUILD_EXTENSIONS=workplace` in the image). No third-party SDK: both
platforms are reached over HTTPS with the standard library, and the Teams
token check uses `cryptography`, which pheasant already depends on.

## Setting it up

| Platform | Environment | Paste into the app's settings |
|---|---|---|
| Slack | `PHEASANT_SLACK_SIGNING_SECRET`, `PHEASANT_SLACK_BOT_TOKEN` | Event Subscriptions URL `https://<region>/workplace/slack/events`; bot events `app_mention`, `message.im`; scopes `app_mentions:read`, `chat:write`, `im:history`, `im:write`, `channels:history`, `groups:history`, `users:read` |
| Teams | `PHEASANT_TEAMS_APP_ID`, `PHEASANT_TEAMS_APP_PASSWORD` (`PHEASANT_TEAMS_TENANT_ID` for a single-tenant bot) | Messaging endpoint `https://<region>/workplace/teams/messages` |

Admin → Slack & Teams shows whether each credential reached the region, the two
addresses, and the region's choices (`public_url` for links, whether an unbound
channel answers, direct messages, where saved threads go).

## How it behaves

- **A chat account is linked to a person once.** The first message from an
  unknown account gets a private code and a link to `/workplace?code=...`;
  whoever signs in there and confirms becomes that account's identity, and every
  later answer runs as them, under their access. Removing their access removes
  the bot's answers too.
- **A channel answers from the sources an Admin bound it to**
  (`PUT /workplace/bindings`, MCP `bind_workplace_channel`). An answer's
  citations are filtered to those sources; an unbound channel is refused unless
  the region allows it.
- **`save`** (Contributor or Admin) lands the thread as a Markdown document in
  the channel's save source, through the same submission path as an upload.
  Teams keeps the question and answer turns only: reading a whole channel thread
  needs Microsoft Graph permissions this extension does not ask for.
- **Notices** are read from the watch and gap tables on a cursor and sent once
  per account (`/workplace/delivery`, MCP `set_notice_delivery`), with quiet
  hours that hold a notice until they end.

The webhooks are the only routes that skip the region's token: each checks the
platform's signature (Slack's HMAC, the Bot Framework's signed JWT) before it
reads the body. Tests: `tests/test_workplace.py`.
