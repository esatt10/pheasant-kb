# Find and change a setting

Admin has seven areas. A page never shows more than 15 settings. An area with nothing in it for
you is left out.

| Area | What is there |
|---|---|
| People and access | Who may use this install, organizations, sign-in |
| Agents | What a session starts with, approvals and deletes, schedules, runs and retries, agents over A2A |
| Answers and models | Models, web search, kept answers, live sources, saved reports |
| Knowledge bases | Every knowledge base, who can open it, the content guard |
| Spending and records | Usage, limits, the audit trail, telemetry |
| Apps | GTM, Slack and Teams, other extensions |
| System | Health, the configuration file, the kill switch |

**Find a setting** by its name or by everyday words: *trash* finds how long deleted things are
kept, *budget* finds every limit in dollars. Older addresses such as `/admin?tab=web-search`
still open the right page.

Every setting shows its value and where that value comes from: the standard, a change for the
workspace, a change for one knowledge base, or an Admin's lock. **Reset** takes a change back.
What needs you is said at the top of every page, and **Pause all agents** is beside the search.

## The same list everywhere

| | How |
|---|---|
| UI | Admin |
| HTTP | `GET /admin/settings?q=trash`, `PUT /admin/settings`, `GET /admin/needs` |
| MCP | `admin_settings` with `action` `find`, `set`, `reset` or `needs` |

```bash
curl -X PUT "$PHEASANT/admin/settings" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"name": "agents.hold_days", "value": 30}'
```

A `value` of `null` resets it. `locked` holds a session default for everyone; only session
defaults can be locked. Name a knowledge base (`/k/<knowledge base>/admin/settings`) to change
a setting for that one alone, where the setting allows it.

## Who may change what

Seeing the list needs `settings.manage` (a Contributor or an Admin). What an agent may do, what a
delete asks for and what a session starts with are an Admin's. Spending limits, sign-in length and
how often sources sync are the operator's. Each setting says who can change it. Every change is in
the audit trail.
