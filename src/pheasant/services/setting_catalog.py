from __future__ import annotations

from dataclasses import dataclass

PEOPLE, AGENTS, ANSWERS, BASES = "people", "agents", "answers", "bases"
SPENDING, APPS, SYSTEM = "spending", "apps", "system"
AREAS = (
    (PEOPLE, "People and access", "Who may use this install, what they may do, and sign-in."),
    (AGENTS, "Agents", "What agents start with, may do and must ask for."),
    (ANSWERS, "Answers and models", "Models, web search, saved answers and live sources."),
    (BASES, "Knowledge bases", "Every knowledge base, who can open it, and its content guard."),
    (SPENDING, "Spending and records", "Use, cost, limits, the audit trail and telemetry."),
    (APPS, "Apps", "GTM, Slack, Teams and other extensions."),
    (SYSTEM, "System", "Health, the configuration file and the kill switch."),
)
SWITCH, CHOICE, NUMBER, TEXT, MANY, OBJECT = "switch", "choice", "number", "text", "many", "object"
SETTINGS_MANAGE, SECURITY, OPERATOR = "settings.manage", "security.manage", "operator"
MOST_ON_A_PAGE = 15


@dataclass(frozen=True)
class Page:
    id: str
    area: str
    label: str
    needs: str


@dataclass(frozen=True)
class Item:
    section: str
    key: str
    page: str
    label: str
    says: str
    kind: str = NUMBER
    choices: tuple[str, ...] = ()
    unit: str = ""
    who: str = SETTINGS_MANAGE
    words: str = ""
    warns: str = ""

    @property
    def name(self) -> str:
        return f"{self.section}.{self.key}"


PAGES = tuple(
    Page(*one)
    for one in (
        ("access", PEOPLE, "Access", SETTINGS_MANAGE),
        ("sessions", AGENTS, "Session defaults", SECURITY),
        ("approvals", AGENTS, "Approvals and deletes", SETTINGS_MANAGE),
        ("schedules", AGENTS, "Schedules", SETTINGS_MANAGE),
        ("runs", AGENTS, "Runs and retries", SETTINGS_MANAGE),
        ("agents", AGENTS, "Agents over A2A", "sources.manage"),
        ("models", ANSWERS, "Models", SECURITY),
        ("web", ANSWERS, "Web search", SETTINGS_MANAGE),
        ("answers", ANSWERS, "Kept answers and live sources", SETTINGS_MANAGE),
        ("saved", ANSWERS, "Saved reports", SETTINGS_MANAGE),
        ("fleet", BASES, "All knowledge bases", SECURITY),
        ("wiki", BASES, "Wiki", SECURITY),
        ("media", BASES, "Pages, pictures and video", SECURITY),
        ("guard", BASES, "Content guard", SETTINGS_MANAGE),
        ("usage", SPENDING, "Usage", SECURITY),
        ("speed", SPENDING, "Speed", SETTINGS_MANAGE),
        ("limits", SPENDING, "Limits", SECURITY),
        ("audit", SPENDING, "Audit", SECURITY),
        ("telemetry", SPENDING, "Telemetry", SECURITY),
        ("health", SYSTEM, "Health", SECURITY),
        ("config", SYSTEM, "Configuration", SETTINGS_MANAGE),
        ("controls", SYSTEM, "Kill switch", SECURITY),
    )
)
MOVED = {"web-search": "web"}


def _web(key: str, label: str, says: str, kind: str = CHOICE, **more: object) -> Item:
    return Item("web_research", key, "web", label, says, kind, **more)  # type: ignore[arg-type]


def _media(key: str, label: str, says: str, kind: str = CHOICE, **more: object) -> Item:
    return Item("media", key, "media", label, says, kind, who=SECURITY, **more)  # type: ignore[arg-type]


def _wiki(key: str, label: str, says: str, kind: str = NUMBER, **more: object) -> Item:
    return Item("wiki", key, "wiki", label, says, kind, who=SECURITY, **more)  # type: ignore[arg-type]


def _agents(page: str, key: str, label: str, says: str, **more: object) -> Item:
    return Item("agents", key, page, label, says, **more)  # type: ignore[arg-type]


def _saved(key: str, label: str, says: str, kind: str = NUMBER, **more: object) -> Item:
    return Item("artifacts", key, "saved", label, says, kind, **more)  # type: ignore[arg-type]


ITEMS = (
    Item(
        *("session_policy", "session_hours", "access", "Sign-in lasts"),
        "How long a person stays signed in.",
        unit="hours",
        who=OPERATOR,
        words="login logout session timeout",
    ),
    Item(
        *("session_policy", "session_idle_minutes", "access", "Signed out when idle"),
        "How long without use before a person is signed out. 0 is never.",
        unit="minutes",
        who=OPERATOR,
        words="login logout inactivity timeout",
    ),
    _agents(
        *("approvals", "approval_hours", "An approval waits"),
        "How long a card waits to be pressed before it lapses.",
        who=SECURITY,
        unit="hours",
        words="card expire confirm",
    ),
    _agents(
        *("approvals", "hold_days", "Deleted things are kept"),
        "How long something deleted can still be brought back.",
        who=SECURITY,
        unit="days",
        words="trash undo restore recycle bin retention",
    ),
    _agents(
        *("approvals", "delete_batch", "One press deletes at most"),
        "A longer list asks once for each part.",
        who=SECURITY,
        unit="items",
        words="bulk remove",
    ),
    _agents(
        *("approvals", "second_press", "A second press for money and people"),
        "Whether steps in a list that cost money or reach other people wait for a press of "
        "their own. Off, one press runs every step the card shows. Deletes always have their own.",
        who=SECURITY,
        kind=SWITCH,
        words="do all steps list approve cost share",
    ),
    _agents(
        *("approvals", "tab_actions_first", "The open tab's actions first"),
        "Whether the agent first reads a request against only the open tab's actions, and against "
        "all of them when none fits. Shorter for the AI model to read.",
        who=SECURITY,
        kind=SWITCH,
        words="faster quick speed popup page plan",
    ),
    _agents(
        *("approvals", "first_step_early", "Show the first step early"),
        "Whether steps appear as words while the agent is still planning the rest. It starts "
        "planning before it knows that a change was asked for, so some plans are paid for "
        "and not used.",
        who=SECURITY,
        kind=SWITCH,
        words="faster quick speed stream plan",
    ),
    _agents(
        *("approvals", "keys_delete_at_once", "Scripts delete at once"),
        "Whether a delete sent with an access key happens without a person's press.",
        who=SECURITY,
        kind=SWITCH,
        words="api key remove script",
    ),
    _agents(
        *("approvals", "tools_delete_at_once", "MCP tools delete at once"),
        "Whether MCP delete tools act without a person's press.",
        who=SECURITY,
        kind=SWITCH,
        words="claude codex cursor remove",
    ),
    _agents(
        *("approvals", "session_words_days", "Session words are kept"),
        "How long what was said to an agent is kept. What was done stays.",
        who=SECURITY,
        unit="days",
        words="privacy transcript history retention",
    ),
    _agents(
        *("approvals", "runs_per_person", "Requests at once"),
        "How many followed requests one person has at work at once.",
        who=SECURITY,
        words="parallel concurrency",
    ),
    _agents(
        *("approvals", "own_agent_addresses", "Private agent addresses"),
        "Whether a person may switch on an A2A address only they can find.",
        who=SECURITY,
        kind=SWITCH,
        words="a2a personal",
    ),
    _agents(
        *("approvals", "own_agent_tools", "Your agent over MCP"),
        "Whether /mcp/me is served.",
        who=SECURITY,
        kind=SWITCH,
        words="tools personal",
    ),
    _agents(
        *("approvals", "finding_unused_days", "Unused findings expire"),
        "A shared finding nobody used for this long expires.",
        unit="days",
    ),
    _agents(
        *("approvals", "space_idle_hours", "Idle job spaces close"),
        "A space agents share for one job closes after this long untouched.",
        unit="hours",
    ),
    _agents(
        *("approvals", "claim_minutes", "A claimed part is held"),
        "How long one agent holds a part of a job without going on.",
        unit="minutes",
    ),
    _agents(
        *("schedules", "schedules_per_person", "Schedules each person"),
        "How many schedules one person keeps, paused ones included.",
        words="limit tasks cron recurring automation",
    ),
    _agents(
        *("schedules", "schedules_act", "Schedules may change things"),
        "Off: they only read and report. On: they also do the steps a person approved.",
        who=SECURITY,
        kind=SWITCH,
        words="act write automation steps",
    ),
    _agents(
        *("schedules", "workspace_schedules", "Workspace schedules"),
        "Admins can save schedules the Workspace agent runs, with only the rights they tick.",
        who=SECURITY,
        kind=SWITCH,
        words="shared team automation",
    ),
    _agents(
        *("schedules", "schedules_per_workspace", "Schedules the workspace can hold"),
        "Active and paused schedules of the Workspace agent.",
        who=SECURITY,
        words="limit shared team",
    ),
    _agents(
        *("schedules", "jobs_per_workspace_per_hour", "The Workspace agent's runs an hour"),
        "Runs that use a model. The rest wait for the next hour.",
        who=SECURITY,
        words="rate limit",
    ),
    _agents(
        *("schedules", "workspace_daily_limit", "The Workspace agent's spending a day"),
        "Work above it waits for the next day.",
        who=SECURITY,
        unit="dollars",
        words="cost budget money",
    ),
    _agents(
        *("schedules", "workspace_takeover_days", "Time to take over a workspace schedule"),
        "When the Admin or key that saved one loses its rights, it pauses after this time.",
        who=SECURITY,
        unit="days",
        words="withdrawn key orphan",
    ),
    _agents(
        *("schedules", "schedule_steps", "Steps in one schedule"),
        "How many things one schedule may do in a run.",
        words="actions limit",
    ),
    _agents(
        *("schedules", "schedule_days", "A schedule ends after"),
        "It stops on its last day unless its owner renews it.",
        unit="days",
        words="expire renew lifetime",
    ),
    _agents(
        *("schedules", "schedule_delete_hours", "A schedule asks to delete at most every"),
        "It never deletes by itself. It shows its owner one card in this time.",
        unit="hours",
        words="remove approval daily",
    ),
    _agents(
        *("schedules", "code_runs_per_person_per_hour", "Runs an hour without a model"),
        "How many runs that only do saved steps one person's schedules start in an hour.",
        words="rate limit steps",
    ),
    _agents(
        *("schedules", "jobs_per_person_per_hour", "Runs an hour each person"),
        "How many runs that use a model one person's work starts in an hour.",
        words="rate limit",
    ),
    _agents(
        *("runs", "max_running", "Runs at the same time"),
        "How many of these runs this install does at once.",
        words="parallel concurrency",
    ),
    _agents(
        *("runs", "max_jobs_per_change", "Runs one change starts"),
        "The most runs a single change can set off.",
        words="fan out explode trigger",
    ),
    _agents(
        *("runs", "max_cause_depth", "Runs that start runs"),
        "How deep one run may set off another.",
        words="loop chain recursion",
    ),
    _agents(
        *("schedules", "join_seconds", "Changes joined into one run"),
        "Changes this close together start one run.",
        unit="seconds",
        words="debounce wait",
    ),
    _agents(
        *("runs", "max_event_age_hours", "Old changes are skipped"),
        "A change older than this starts nothing.",
        unit="hours",
    ),
    _agents(
        *("runs", "max_documents_per_sync", "A large sync starts nothing"),
        "A sync that changed more documents than this starts no run for each.",
        unit="documents",
    ),
    _agents(
        *("runs", "ready_items_per_day", "Prepared items a day"),
        "How many prepared items one person is shown in a day.",
    ),
    _agents(
        *("runs", "pause_after_failures", "Paused after failures"),
        "How many failures in a row pause a schedule.",
    ),
    _agents(
        *("runs", "trial_hours", "Trial before it runs"),
        "How long work only counts what it would do before it may run.",
        unit="hours",
    ),
    _agents(
        *("runs", "job_seconds", "One run lasts at most"),
        "The longest one run may work.",
        unit="seconds",
        words="timeout",
    ),
    _agents(
        *("runs", "claim_seconds", "A silent worker loses its run"),
        "How long a worker may be silent before another takes over.",
        unit="seconds",
    ),
    _agents(
        *("runs", "retry_seconds", "Waits between tries"),
        "The waits before a failed run is tried again.",
        kind=MANY,
        unit="seconds",
    ),
    Item(
        *("sync_schedule", "default_source_interval_seconds", "schedules", "Sources sync every"),
        "How often a source that sets nothing itself is read again.",
        unit="seconds",
        who=OPERATOR,
        words="refresh cadence update frequency",
    ),
    Item(
        *("model_defaults", "chat", "models", "Model that writes"),
        "The model answers use unless a session picks another.",
        CHOICE,
        who=SECURITY,
        words="llm gpt claude default ai",
    ),
    Item(
        *("model_defaults", "decision", "models", "Model that judges"),
        "The model that checks whether an answer holds.",
        CHOICE,
        who=SECURITY,
        words="llm grader check default",
    ),
    _web(
        *("mode", "When answers read the web"),
        "How often an answer may search the internet.",
        choices=("off", "fallback", "always", "agentic"),
        words="internet online search google browse",
    ),
    _web(
        *("keep", "Keep the pages an answer cites"),
        "Cited pages become a source, so they are found next time.",
        SWITCH,
        words="internet save",
    ),
    _web(
        *("max_pages", "Pages read for an answer"),
        "The most web pages one answer reads.",
        NUMBER,
        words="internet",
    ),
    _web(
        *("results_per_search", "Results for each search"),
        "How many results one web search asks for.",
        NUMBER,
    ),
    _web(
        *("effort", "Web effort"),
        "How hard an answer looks on the web.",
        choices=("low", "medium", "high"),
    ),
    _web(
        *("providers", "Search services, in order"),
        "Which services are asked, first to last.",
        MANY,
        choices=("searxng", "exa"),
        words="searxng exa provider engine",
    ),
    _web(
        *("exa_type", "Exa search type"),
        "Lite is fastest; deep takes seconds and costs more.",
        choices=("lite", "auto", "deep-lite", "deep"),
    ),
    _web(
        *("exa_passages", "Read Exa's excerpts"),
        "Use the excerpts Exa returns and fetch no pages.",
        SWITCH,
    ),
    _web(
        *("exa_monthly_cap_dollars", "Exa in a month"),
        "The most a knowledge base spends on Exa in a month. Empty is no cap.",
        NUMBER,
        unit="dollars",
        words="budget limit cost",
    ),
    _web(
        *("exa_over_cap", "Over the Exa cap"),
        "Go on with the other service, or refuse the web.",
        choices=("fallback", "refuse"),
    ),
    Item(
        *("web_search", "exa_workspace_monthly_cap_dollars", "web", "Exa, all knowledge bases"),
        "The most this workspace spends on Exa in a month. Empty is no cap.",
        unit="dollars",
        who=SECURITY,
        words="budget limit cost",
    ),
    Item(
        *("web_search", "exa_features", "web", "Where Exa is used"),
        "Answers, GTM research and web tables.",
        MANY,
        choices=("answers", "gtm", "websets"),
        who=SECURITY,
    ),
    Item(
        *("web_search", "exa_connection", "web", "Exa connection"),
        "The connection that holds the Exa key.",
        TEXT,
        who=SECURITY,
    ),
    _media(
        *("pages", "Pages and pictures"),
        "Reads scans, slides and pictures that have no text of their own. Reading every page "
        "also finds charts and drawings.",
        choices=("off", "auto", "every"),
        words="scan ocr image photo chart slide diagram pdf",
        warns="Reading costs money the first time. A file that doesn't change costs nothing again.",
    ),
    _media(
        *("recordings", "Video and sound files"),
        "Turns speech into words with times, and can also describe what is on screen.",
        choices=("off", "words", "words_and_picture"),
        words="video audio sound speech transcript transcription podcast meeting mp4 mp3",
        warns="Sound is sent to the speech service. An hour of video costs about 20 cents.",
    ),
    _media(
        *("online_video", "Online video"),
        "Video files on open web addresses are read. YouTube and Vimeo get a link card, unless "
        "Google may read a public YouTube video when a person asks.",
        choices=("allowed_files", "google"),
        words="youtube vimeo link google gemini",
        warns="Google gets the video's address and charges for its length.",
    ),
    _media(
        *("page_videos", "Videos in web pages"),
        "Videos found in a page are listed for a person to choose, or read at once up to the "
        "cost limit.",
        choices=("list", "read_allowed"),
        words="embedded video website page crawl",
    ),
    _media(
        *("sponsors", "Sponsor segments"),
        "What happens to paid messages in online videos and podcasts: left out of answers, only "
        "marked, or not looked for.",
        choices=("keep", "mark", "skip"),
        words="ads adverts advertising sponsor podcast",
    ),
    _media(
        *("speech_service", "Speech service"),
        "Which service turns sound into words first. ElevenLabs Scribe needs a connection.",
        choices=("mai", "scribe"),
        words="transcription elevenlabs scribe microsoft mai speech",
    ),
    _media(
        *("ask_above_dollars", "Ask an Admin above"),
        "Reading a source's files waits for an Admin's yes when it costs more than this.",
        NUMBER,
        unit="dollars",
        words="spend budget limit approve money",
    ),
    _wiki(
        *("enabled", "Living wiki"),
        "Whether pheasant writes pages about each knowledge base and keeps them current.",
        SWITCH,
        words="wiki pages encyclopedia summaries okf",
        warns="Turning it on may spend up to the first build limit once for each knowledge base.",
    ),
    _wiki(
        *("publishing", "A changed page"),
        "publish: goes live when every sentence is supported. ask: always waits for a steward.",
        CHOICE,
        choices=("publish", "ask"),
        words="wiki review steward hold",
    ),
    _wiki(
        *("first_build_limit", "First build may cost"),
        "The most a knowledge base's first pages may cost, once.",
        unit="dollars",
        words="wiki spend budget money",
    ),
    _wiki(
        *("monthly_limit", "Upkeep may cost"),
        "The most keeping every wiki here current may cost in a month.",
        unit="dollars",
        words="wiki spend budget money month",
    ),
    _wiki(
        *("min_documents", "A subject needs"),
        "How many documents must mention a subject before it gets a page.",
        unit="documents",
        words="wiki threshold",
    ),
    _wiki(
        *("max_pages", "Most pages"),
        "How many topics a knowledge base's wiki covers, the most relevant first.",
        unit="pages",
        words="wiki size",
    ),
    _wiki(
        *("new_pages_per_sync", "New pages at a time"),
        "How many new pages one round of upkeep may write.",
        unit="pages",
        words="wiki pace",
    ),
    Item(
        *("answer_reuse", "mode", "answers", "Reuse an answer"),
        "A repeat that finds the same evidence gets the kept answer, with no model call.",
        CHOICE,
        choices=("off", "auto"),
        words="cache repeat save tokens",
    ),
    Item(
        *("answer_reuse", "ttl_seconds", "answers", "An answer is kept for"),
        "How long a kept answer may be reused.",
        unit="seconds",
        words="cache",
    ),
    Item(
        *("live_sources", "enabled", "answers", "Live sources"),
        "Whether answers may ask live sources, such as MCP servers.",
        SWITCH,
        words="mcp realtime",
    ),
    Item(
        *("live_sources", "default", "answers", "Live sources by default"),
        "Whether an answer asks them when nobody says.",
        CHOICE,
        choices=("include", "exclude"),
    ),
    Item(
        *("live_sources", "timeout_seconds", "answers", "A live source may take"),
        "How long an answer waits for one live source.",
        unit="seconds",
    ),
    Item(
        *("live_sources", "max_results", "answers", "Live results"),
        "How many results one live source adds.",
    ),
    Item(
        *("live_sources", "calls_per_minute", "answers", "Live calls a minute"),
        "The most calls to one live source in a minute.",
        words="rate limit",
    ),
    _saved(
        *("auto_save", "Save every made report"),
        "Keep what the agent composes without being asked.",
        SWITCH,
        words="artifact automatic",
    ),
    _saved(
        *("index_on_save", "Search it right away"),
        "Read a saved report into search as soon as it is saved.",
        SWITCH,
        words="artifact index",
    ),
    _saved(
        *("index_interval_seconds", "Read saved reports every"),
        "How often saved reports are read when not at once.",
        unit="seconds",
    ),
    _saved(
        *("yield_to_content", "Let other sources go first"),
        "Saved reports wait while other sources sync.",
        SWITCH,
    ),
    _saved(
        *("retention_days", "Saved reports are kept"),
        "Archived after this many days. 0 keeps them.",
        unit="days",
        words="artifact delete expire retention",
    ),
    _saved(
        *("retention_kinds", "Only these kinds expire"),
        "Which kinds the time above applies to. Empty is all.",
        MANY,
    ),
    _saved(
        *("job_retention_days", "Finished jobs are kept"),
        "How long the record of a finished job stays.",
        unit="days",
        words="history",
    ),
    _saved(
        *("taxonomy_enabled", "Read headings in saved reports"),
        "Cut saved reports at their headings.",
        SWITCH,
    ),
    _saved(
        *("watches_enabled", "Watched questions"),
        "Ask a watched question again when its sources change.",
        SWITCH,
        words="alert notify monitor",
    ),
    _saved(
        *("watch_recheck_seconds", "Look for changes every"),
        "How often watched questions are looked at.",
        unit="seconds",
    ),
    _saved(
        *("watch_reanswers_per_pass", "Answers again at once"),
        "How many watched questions are answered again in one round.",
    ),
    _saved("enabled", "Saved reports", "Whether answers and files can be saved here.", SWITCH),
    Item(
        *("content_guard", "enabled", "guard", "Content guard"),
        "Mask secrets and identifiers before anything is indexed.",
        SWITCH,
        words="pii secrets sensitive privacy mask dlp",
        warns="New documents will be indexed without being checked. Turn the content guard off?",
    ),
    Item(
        *("content_guard", "business_contact_exception", "guard", "Keep business contacts"),
        "Company emails and phones stay readable in GTM pages.",
        SWITCH,
        words="gtm email phone",
    ),
    Item(
        *("content_guard", "actions", "guard", "What happens to each kind"),
        "Mask, hold, block or allow, for each kind of sensitive content.",
        OBJECT,
        words="pii secrets",
    ),
    Item(
        *("content_guard", "custom_patterns", "guard", "Your own patterns"),
        "Text that holds a document until somebody looks.",
        OBJECT,
        words="regex",
    ),
    Item(
        *("content_guard", "disabled", "guard", "Checks switched off"),
        "Checks that do not run.",
        MANY,
        warns="New documents will not be checked for this. Switch the check off?",
    ),
    Item(
        *("region_controls", "monthly_spend_limit", "limits", "All models in a month"),
        "When it is reached, every model call stops until the next month.",
        unit="dollars",
        who=OPERATOR,
        words="budget cap cost money bill",
    ),
    Item(
        *("region_controls", "deep_answer_spend_limit", "limits", "One deep answer"),
        "A deep answer finishes with what it has at this cost.",
        unit="dollars",
        who=OPERATOR,
        words="budget cap research",
    ),
    Item(
        *("region_controls", "max_concurrent_deep_answers", "limits", "Deep answers at once"),
        "How many deep answers each server works on.",
        who=OPERATOR,
        words="parallel concurrency",
    ),
    Item(
        *("region_controls", "max_concurrent_answers", "limits", "Answers at once"),
        "How many answers each server works on. Others wait their turn.",
        who=OPERATOR,
        words="parallel concurrency busy",
    ),
    _agents(
        *("limits", "monthly_limit", "Agents in a month"),
        "The most all work that runs by itself may cost in a month.",
        unit="dollars",
        words="budget cap cost",
    ),
    _agents(
        *("limits", "person_daily_limit", "Each person's agent in a day"),
        "The most one person's own work may cost in a day.",
        unit="dollars",
        words="budget cap cost",
    ),
    _agents(
        *("limits", "person_weekly_limit", "Each person's agent in a week"),
        "The most one person's own work may cost in a week.",
        unit="dollars",
        words="budget cap cost",
    ),
    _agents(
        *("limits", "scheduled_run_limit", "One scheduled run"),
        "The most one scheduled run may cost.",
        unit="dollars",
        words="budget cap cost",
    ),
    _agents(
        *("limits", "item_limit", "One prepared item"),
        "The most one prepared item may cost.",
        unit="dollars",
        words="budget cap cost",
    ),
    _agents(
        *("limits", "notice_share", "Tell the owner at"),
        "The share of a limit at which its owner is told. 0.8 is 80%.",
        words="warn alert budget",
    ),
    _agents(
        *("limits", "speech_minutes_per_day", "Listening in a day"),
        "New speech one person may make in a day.",
        unit="minutes",
        words="voice audio read aloud",
    ),
)


def pages_of(area: str) -> list[Page]:
    return [page for page in PAGES if page.area == area]
