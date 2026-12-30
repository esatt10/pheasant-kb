# pheasant documentation

pheasant is a **knowledge harness** for you and your agents. It turns your
sources (git repositories, folders, PDFs and Office documents, images and
audio, web pages, Google Drive, OneDrive and SharePoint, and APIs) into searchable,
cited knowledge bases you can ask, correct and manage in plain words, from a web
app, MCP, an HTTP API, Slack or Teams.

A region is a set of tiers (api, graph, indexer, workers, logger) over
PostgreSQL and NATS JetStream. Locally that is **pheasant-kb**, `compose.yaml`
at the repository root. [Deployment](deployment.md) lists the other ways to run
it: behind a web address, with no internet, with your own models, or on Azure.

## Start here

**macOS / Linux**

```bash
git clone https://github.com/esatt10/pheasant-kb && cd pheasant-kb && echo "OPENAI_API_KEY=sk-..." > .env && docker compose up -d
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/esatt10/pheasant-kb; cd pheasant-kb; Set-Content .env "OPENAI_API_KEY=sk-..."; docker compose up -d
```

Then open <http://127.0.0.1:8765>. The rest of the documentation uses this
stack as its reference.

| | |
|---|---|
| **[Run pheasant-kb](pheasant-kb/index.md)** | The one line, the token, your first sources, connecting an agent, what each container does |
| **[Configure it](pheasant-kb/configure.md)** | Models, sources, host folders, retrieval, ingestion, and the features you can turn off |
| **[Scale it](pheasant-kb/scale.md)** | Memory, CPU, storage, the vector store, workers and the indexer: which one is limited, and which number to move |
| **[Operate it](pheasant-kb/operate.md)** | Status, upgrades, backups, token rotation and troubleshooting |
| **[Give it a web address](how-to/public-address.md)** | One HTTPS address for a stack on your own machine, reachable from a phone or another computer with the API key |
| **[Deploy it](deployment.md)** | The tiers, production on Azure Container Apps, the generic fleet file, sharding, probes and storage |

## Use it

| You want to… | Go here |
|---|---|
| Ask questions and browse sources in the web UI | [Ask your knowledge base](how-to/chat-and-ui.md) |
| Get longer answers, follow-ups and diagrams | [Answers, conversations and visuals](how-to/conversations-and-visuals.md) |
| Ask, correct and manage by writing in plain words, in one knowledge base or all of them | [Talk to the agent](how-to/talk-to-the-agent.md) |
| Have several things done with one press, keep them as a set, and use the agent on any page | [Several steps and sets](how-to/action-sets.md) |
| Read, steward and switch off the wiki written from your documents | [The living wiki](how-to/living-wiki.md) |
| See what the agent did, undo it, and set or lock what a session may use | [Agent sessions](how-to/agent-sessions.md) |
| Correct a wrong answer, or undo "unanswered" | [Corrections](how-to/corrections.md) |
| See how often sources are used | [Source usage](how-to/source-usage.md) |
| Have an agent prepare work for you | [Always-on agent](how-to/always-on-agent.md) |
| See what the agent can do, and add to it | [Agent actions](how-to/agent-actions.md) |
| Have something done later or again | [Scheduled tasks](how-to/scheduled-tasks.md) |
| Hear an answer or a draft read aloud | [Listen](how-to/listen.md) |
| Let agents share what they learn | [Agents share knowledge](how-to/agents-share-knowledge.md) |
| Answer from the web when the sources fall short | [Web research](how-to/web-research.md) |
| Ask what the knowledge base held on a past date | [Time travel](how-to/time-travel.md) |
| Keep the disk and memory in hand, restore a held file | [Upkeep](how-to/upkeep.md) |
| See what limits work pheasant starts by itself | [Agent safeguards](how-to/agent-safeguards.md) |
| Build a knowledge base out of ones you already have | [Knowledge Builder](how-to/knowledge-builder.md) |
| Keep several knowledge bases on one installation | [Knowledge bases](how-to/knowledge-bases.md) |
| Save pages, highlights and what your agents read | [Captures](how-to/capture.md) · [Trail](how-to/trail.md) · [AI history](how-to/ai-history.md) · [Agent searches](how-to/agent-research-plugin.md) |
| Find the questions nobody could answer | [Knowledge gaps](how-to/knowledge-gaps.md) |
| Ask about spreadsheets by calculating | [Tables](how-to/table-pilot.md) |
| Keep secrets and personal details out of the index | [Content guard](how-to/content-guard.md) |
| Share with a team: permissions, verified answers, an audit trail | [Team ready](how-to/team-ready.md) |
| Send a knowledge base to someone as one file | [Knowledge packs](how-to/knowledge-packs.md) |
| Let another company ask a knowledge base | [Serve a knowledge base](how-to/serve-a-knowledge-base.md) |
| Search with Exa, cap and log its spend, link Websets | [Exa](how-to/exa.md) |
| Research a business for GTM and HubSpot | [GTM company research](how-to/gtm-research.md) |
| Build or install an extension | [Extension protocol](extensions.md) |
| Keep composed files, reports and threads | [Keep what pheasant generates](how-to/artifacts.md) |
| Write a document whose every sentence shows its source, and export it in six formats | [Grounded drafts](how-to/grounded-drafts.md) |
| Be told when an answer changes, or before a saved artifact goes | [Watched questions](how-to/watched-questions.md) |
| Ask about a file the moment you add it, before it is indexed | [Ask as you add](how-to/ask-as-you-add.md) |
| Know when a write is searchable, and fix what would not read | [Index partitions, receipts and the ingest monitor](how-to/index-partitions.md) |
| Let other agents ask a knowledge base over A2A, or ask theirs | [Agents](how-to/agents-a2a.md) |
| Search Linear, Jira or another MCP server at question time, with an @key | [Live sources](how-to/live-sources.md) |
| Give a coding agent your knowledge base | [Attach to a coding agent](how-to/attach-to-coding-agent.md) · [Use pheasant from a terminal](how-to/terminal.md) · [MCP tools](mcp_tools.md) |
| Let agents record and recall facts | [Give your agents durable records](how-to/agent-records.md) |
| Add sources and keep them fresh | [Configure sources](how-to/sources.md) · [Sync schedules](how-to/sync-schedules.md) · [SharePoint and OneDrive](how-to/sharepoint-onedrive.md) |
| Index documents, images and audio well | [Document ingest](how-to/document-ingest.md) · [Structured documents](how-to/structured-documents.md) · [Images and audio](how-to/multimodal-ingest.md) · [Pages, pictures and video](how-to/pages-pictures-video.md) · [OKF bundles](how-to/okf-bundles.md) |
| Know whether retrieval is any good, and fix it | [Knowledge effectiveness](knowledge-effectiveness.md) · [Retrieval tuning](retrieval-tuning.md) |
| Score a build on public tests | [Public benchmarks](benchmarks.md) |
| Host a region for other people | [Host a region](how-to/hosted-regions.md) · [Company workspaces](how-to/workspaces.md) · [Roles](how-to/roles.md) · [Customer runbook](how-to/customer-runbook.md) |
| Run it with nothing leaving the network | [Self-hosted profile](pheasant-kb/self-hosted.md) · [Install without internet](pheasant-kb/offline-install.md) |
| See what each setup was tested for | [Profiles](pheasant-kb/profiles.md) · [Compatibility](compatibility.md) · [Speed and recall](scale-report.md) |
| Sign in on your own machine without an identity provider | [Local account](how-to/local-account.md) |
| Keep the passages an answer used | [Private evidence history](how-to/fluid-evidence-history.md) |
| Run services on a login that cannot change tables | [Database logins](how-to/database-logins.md) |
| Change the embedding model | [Switch without a gap](how-to/switch-embedding-models.md) |

## Understand it

| | |
|---|---|
| [Architecture](architecture.md) | How the tiers, the stores and the planes fit together |
| [The graph model](graph_model.md) | Node and edge types, stable ids |
| [Artifact records](artifact-records.md) | Records, validity, steering, compaction, isolation |
| [Observation and record formation](observation-and-formation.md) | The interaction ledger, the log tier, the formation rules |
| [Security](security.md) | The trust boundaries and the startup refusals that hold them |
| [Stress-test readiness](stress-test-readiness.md) | The capability contract and the go/no-go gates |

## Reference

| | |
|---|---|
| [Configuration](configuration.md) | Every setting, and the defaults table |
| [HTTP API](reference/http-api.md) | Every route |
| [MCP tools and resources](mcp_tools.md) | Every tool an agent can call |
| [Interface matrix](reference/interfaces.md) | Each capability on the CLI, HTTP, the UI and MCP |
| [Parquet export schema](reference/export-schema.md) | What an outside reader of `/exports` gets |
| [Connector SDK](reference/connector-sdk.md) | Writing a third-party source connector |
| [UI guidelines](ui-guidelines.md) | Rules for every screen, core and extension |
| [Proposals](proposals/README.md) | Product proposals, built and open |
| [Troubleshooting](troubleshooting.md) | Symptoms and fixes |
