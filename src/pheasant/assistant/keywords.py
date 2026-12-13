"""First-word keywords: the reader says what kind of answer they want.

The routers in ``assistant.routing`` read a question's *words* for its length
and whether it wants a picture, and ``assistant.inventory`` reads whether it is
about the knowledge base itself. Rules are right most of the time and cost
nothing, and a reader who knows what they want should not have to phrase the
question so a rule notices. A keyword says it directly:

* **Shape** of a written answer: ``@table``, ``@list``, ``@steps``,
  ``@compare``, ``@quotes``, ``@brief``. Each adds one FORMAT instruction to
  the answering prompt (:data:`FORM_INSTRUCTIONS`). The grounding rules are
  unchanged, so every cell, bullet and step still cites its passage.
* **Length**: ``@overview`` (medium) and ``@detailed`` (long), the same pins
  the request's ``depth`` takes.
* **Kind of answer**: ``@compose`` (aliases ``@build``, ``@scaffold``) pins
  the request's ``intent`` to ``compose``: a new artifact assembled from what
  the sources document (``chat.COMPOSE_SYSTEM``), the shape a "write the
  configuration that…" question is read as anyway, for a question that does not
  happen to lead with the verb.
* **Pictures**: ``@diagram`` and any diagram shape by name
  (``@timeline``, ``@flow``, ``@mindmap`` ...), the same pins as ``visual``.
* **Deterministic answers**, with no model in the path: ``@search`` (the
  ranked hybrid-search hits, as a table), and the index lookups ``@source``,
  ``@doc``, ``@docs``, ``@links``, ``@taxonomy`` and ``@more``, which are
  shorthand for ``@pheasant source …``, ``@pheasant document …`` and so on.
  ``@taxonomy`` lists one folder of a source; the web UI also opens its
  source browser there, beside the chat.
* **Scope**, anywhere in the message like ``@pheasant``: ``@current`` (the
  open document), ``@dir`` (its folder, or the folder being browsed) and
  ``@exclude <names>`` (documents to leave out: ``@exclude deploy.md`` or
  ``@exclude "a b.pdf",notes.md``). They narrow whatever else the message
  asks for — an answer, ``@search``, ``@docs``, ``@doc``, ``@links``,
  ``@taxonomy`` — and are resolved by ``services.scope`` against the
  ``current_document`` / ``current_directory`` the caller sends.
* **Extensions**: an installed extension may answer a first-word keyword of
  its own (``@harness`` starts an agentic harness run). Read like ``@remove``:
  the words after it are the extension's, nothing is searched and Pheasant
  calls no model. A built-in keyword always wins a name an extension also
  declares, so installing one cannot change what an existing keyword does.
* **Changing the index**: ``@remove <names>`` removes documents from the index
  and holds them out of every later sync (``services.archive``), and
  ``@current @remove`` removes the open document. A name must name one
  document; a folder or connector document can be reinstated, an upload is
  deleted. Nothing is searched and no model is called.
* **Watching**: ``@watch <question>`` answers the question and watches it
  (``services.watches``): it is checked again after each sync of the sources
  it drew on. A bare ``@watch`` watches the previous question. ``@unwatch``
  stops watching the previous question, ``@unwatch <question or id>`` a named
  one, and ``@unwatch all`` every watch; it searches nothing and calls no model.

A keyword counts only as the **first word** of the message (several may lead
it: ``@detailed @table …``), so a question that merely mentions one, or an
email address, is never read as one. ``@pheasant`` is the exception and may
appear anywhere, as it always could. A leading ``@word`` that is no keyword is
left in the question untouched and reported as ``unknown``, so a mistyped
keyword is visible rather than silently searched for.

A keyword wins over the request's own pins (the UI's length selector, say): it
was typed into this message, and the selector is a standing preference.
Everything here is a pure function of the text. Nothing calls a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pheasant.assistant.visual_specs import KINDS, normalize_kind

INVENTORY_KEYWORD = "pheasant"


@dataclass(frozen=True)
class Keyword:
    """One first-word keyword and what it asks for."""

    name: str
    #: ``inventory`` | ``search`` | ``form`` | ``depth`` | ``visual`` | ``watch`` …
    kind: str
    value: str
    summary: str
    example: str
    aliases: tuple[str, ...] = ()
    #: The group it is listed under in help.
    group: str = ""


#: What ``@web`` alone may be followed by to set the region's default.
WEB_SWITCHES = ("on", "off", "status")

KEYWORDS: tuple[Keyword, ...] = (
    Keyword(
        INVENTORY_KEYWORD,
        "inventory",
        "",
        "Ask about the knowledge base itself: sources, documents, links, sync. Anywhere "
        "in the message.",
        "@pheasant list sources",
        group="Answered without a model",
    ),
    Keyword(
        "source",
        "inventory",
        "source",
        "One source in detail: what it holds, by type and folder, and what it links to.",
        "@source notes",
        ("repo",),
        group="Answered without a model",
    ),
    Keyword(
        "doc",
        "inventory",
        "document",
        "One document: outline, symbols, the documents it links to and is linked from.",
        "@doc runbooks/rotation.md",
        ("document", "file"),
        group="Answered without a model",
    ),
    Keyword(
        "docs",
        "inventory",
        "documents",
        "List documents, filtered and paged (add `page 2`).",
        "@docs pdfs in notes",
        ("documents", "files"),
        group="Answered without a model",
    ),
    Keyword(
        "links",
        "inventory",
        "links",
        "Links between documents, per source pair and edge type.",
        "@links between notes and code",
        ("relations", "graph"),
        group="Answered without a model",
    ),
    Keyword(
        "taxonomy",
        "inventory",
        "taxonomy",
        "Browse a source as folders and files, one level at a time. The web UI opens "
        "its source browser beside the chat.",
        "@taxonomy notes guides/",
        ("browse", "folders"),
        group="Answered without a model",
    ),
    Keyword(
        "more",
        "inventory",
        "more",
        "The next page of the last listing in this conversation.",
        "@more",
        ("next",),
        group="Answered without a model",
    ),
    Keyword(
        "current",
        "scope",
        "document",
        "Only the document open in the taxonomy view (current_document). Anywhere in the "
        "message; combines with every other keyword.",
        "@current what does this say about rotation",
        ("this",),
        group="Where to look",
    ),
    Keyword(
        "live",
        "live",
        "include",
        "Ask the live sources too (another system searched now, like Linear), even where "
        "the region leaves them out by default. Each live source also has its own @key.",
        "@live open incidents about the login page",
        group="Where to look",
    ),
    Keyword(
        "nolive",
        "live",
        "exclude",
        "Leave the live sources out: answer from what is indexed here only.",
        "@nolive how is the login page deployed",
        ("local",),
        group="Where to look",
    ),
    Keyword(
        "dir",
        "scope",
        "directory",
        "Only the folder being browsed, or the open document's folder (current_directory).",
        "@dir @docs",
        ("directory", "cwd"),
        group="Where to look",
    ),
    Keyword(
        "exclude",
        "scope",
        "exclude",
        "Leave documents out, by name, path or id: `@exclude deploy.md,notes.md`. Repeatable.",
        "@dir @exclude README.md how is it deployed",
        ("omit", "without"),
        group="Where to look",
    ),
    Keyword(
        "remove",
        "remove",
        "",
        "Remove documents from the index and keep them out of later syncs, by name, path "
        "or id; `@current @remove` removes the open document. Uploads are deleted.",
        "@remove notes/old-runbook.md",
        ("archive",),
        group="Change the index",
    ),
    Keyword(
        "watch",
        "watch",
        "watch",
        "Answer the question and watch it: checked again after each sync, and you are "
        "told when the answer changes. Alone, watches the previous question.",
        "@watch how long do refunds take",
        group="Watching",
    ),
    Keyword(
        "unwatch",
        "watch",
        "unwatch",
        "Stop watching the previous question, a named one (its words or id), or `all`.",
        "@unwatch all",
        group="Watching",
    ),
    Keyword(
        "web",
        "web",
        "always",
        "Read the public web as well as the knowledge base; the pages that helped are "
        "kept as sources. Alone with `on`, `off` or `status`, the region's default.",
        "@web what changed in the latest release",
        ("internet", "online"),
        group="Where to look",
    ),
    Keyword(
        "noweb",
        "web",
        "off",
        "Answer from the knowledge base only, even where web research is on.",
        "@noweb what does our refund policy say",
        ("offline",),
        group="Where to look",
    ),
    Keyword(
        "search",
        "search",
        "",
        "The ranked hybrid-search hits as a table, with no model writing an answer.",
        "@search credential rotation",
        ("find",),
        group="Answered without a model",
    ),
    Keyword(
        "brief",
        "form",
        "brief",
        "At most three sentences.",
        "@brief how does rotation work",
        ("tldr", "short"),
        group="Shape of the answer",
    ),
    Keyword(
        "table",
        "form",
        "table",
        "A Markdown table, a citation in each cell.",
        "@table the services and their ports",
        group="Shape of the answer",
    ),
    Keyword(
        "list",
        "form",
        "list",
        "A bulleted list, one cited point per bullet.",
        "@list the deployment prerequisites",
        ("bullets",),
        group="Shape of the answer",
    ),
    Keyword(
        "steps",
        "form",
        "steps",
        "Numbered steps in order, commands verbatim.",
        "@steps rotate the gateway credentials",
        ("howto",),
        group="Shape of the answer",
    ),
    Keyword(
        "compare",
        "form",
        "compare",
        "A comparison table, one column per thing compared.",
        "@compare text and vector search",
        ("vs",),
        group="Shape of the answer",
    ),
    Keyword(
        "quotes",
        "form",
        "quotes",
        "Verbatim quotes from the sources, each cited.",
        "@quotes what the runbook says about downtime",
        ("quote",),
        group="Shape of the answer",
    ),
    Keyword(
        "overview",
        "depth",
        "medium",
        "A medium-length answer in a few headed sections.",
        "@overview the retrieval pipeline",
        ("medium",),
        group="Length",
    ),
    Keyword(
        "detailed",
        "depth",
        "long",
        "Deep research: searches every aspect, then a sectioned write-up (minutes).",
        "@detailed how indexing works",
        ("long", "report", "deep"),
        group="Length",
    ),
    Keyword(
        "diagram",
        "visual",
        "diagram",
        "A grounded diagram in whichever shape fits; name one (`@timeline`, `@flow`, "
        "`@mindmap`, `@sequence`, `@hierarchy` …) to choose it.",
        "@diagram the sync pipeline",
        ("draw", "visual"),
        group="Pictures",
    ),
    Keyword(
        "compose",
        "intent",
        "compose",
        "Write a new artifact — a configuration, script or set of files — assembled from "
        "what the sources document, checked identifier by identifier before it is returned.",
        "@compose a Terraform module for the storage account and its private endpoint",
        ("build", "scaffold", "artifact"),
        group="Kind of answer",
    ),
)

#: Every name and alias a keyword answers to, without the ``@``.
_BY_NAME: dict[str, Keyword] = {}
for _keyword in KEYWORDS:
    for _name in (_keyword.name, *_keyword.aliases):
        _BY_NAME[_name] = _keyword
#: A diagram shape by name is a keyword too (``@timeline``), except ``table``,
#: which is the written answer's shape: a table that reads in any client.
for _kind in KINDS:
    if _kind != "table" and _kind not in _BY_NAME:
        _BY_NAME[_kind] = Keyword(_kind, "visual", _kind, f"A {_kind} diagram.", f"@{_kind}")

#: The FORMAT instruction each answer shape appends to the answering prompt.
FORM_INSTRUCTIONS = {
    "brief": """

FORMAT: at most three sentences. No headings, no lists. Cite as usual.""",
    "table": """

FORMAT: answer with a Markdown table. Choose the columns the question calls \
for (for example item, what it is, where it is defined). Put each citation \
marker inside the cell it supports. At most one sentence before the table and \
one after it. If the passages hold nothing tabular, say so in one sentence \
instead of inventing rows.""",
    "list": """

FORMAT: answer with a bulleted Markdown list, one point per bullet, each \
bullet ending with the citation for that point. No paragraphs before or after \
beyond one short lead-in line.""",
    "steps": """

FORMAT: answer with numbered steps, in the order they are done. One action per \
step, each citing its passage. Copy commands, paths and code from the passages \
verbatim into fenced code blocks. Never invent a step the passages do not \
state; if they stop short, say where.""",
    "compare": """

FORMAT: a comparison. A Markdown table with one column per thing compared and \
one row per aspect, citations in the cells; then one sentence naming the \
difference that matters most. Leave a cell as "not stated" rather than guess.""",
    "quotes": """

FORMAT: answer with verbatim quotes from the passages. Each quote is a \
Markdown blockquote (`> …`) copied exactly, followed by its citation marker on \
the line after. At most one sentence of framing per quote. Never paraphrase \
inside a quote, and never quote text the passages do not contain.""",
}

_LEADING = re.compile(r"^\s*@(?P<name>[a-z][\w-]*)\b[:,]?\s*", re.IGNORECASE)
#: Scope keywords count anywhere, like ``@pheasant``. ``@exclude`` takes the
#: next token (quoted, or up to whitespace) as its comma-separated names.
_SCOPE_FLAG = re.compile(r"(?<![\w@.])@(?P<name>current|this|dir|directory|cwd)\b[:,]?", re.I)
_NAME = r"(?:\"[^\"]*\"|'[^']*'|“[^”]*”|[^\s,\"'“]+)"
#: After ``, `` a further name must look like a file (a dot or a slash, or
#: quoted), so ``@exclude a.md, what changed`` keeps its question.
_FILEISH = r"(?:\"[^\"]*\"|'[^']*'|“[^”]*”|[^\s,\"'“]*[./][^\s,\"'“]*)"
_SCOPE_EXCLUDE = re.compile(
    rf"(?<![\w@.])@(?P<name>exclude|omit|without)\b[:,]?"
    rf"(?P<arg>\s+{_NAME}(?:,{_NAME}|,\s+{_FILEISH})*)?",
    re.I,
)


@dataclass(frozen=True)
class Directives:
    """What a message's leading keywords asked for, and the question without them."""

    text: str
    used: tuple[str, ...] = ()
    #: A leading ``@word`` that is no keyword, left in ``text``.
    unknown: str | None = None
    #: An index lookup's ``@pheasant`` command (``source``, ``document`` …),
    #: or ``""`` when the message leads with ``@pheasant`` itself.
    inventory: str | None = None
    search: bool = False
    form: str | None = None
    depth: str | None = None
    visual: str | None = None
    why: dict[str, str] = field(default_factory=dict)
    #: ``document`` (``@current``), ``directory`` (``@dir``) or ``None``.
    scope: str | None = None
    #: Names ``@exclude`` gave, unresolved (``services.scope`` resolves them).
    exclude: tuple[str, ...] = ()
    #: Names ``@remove`` gave (empty for ``@current @remove``); ``None`` without it.
    remove: tuple[str, ...] | None = None
    #: An answer shape the message pins (``@compose``), the request's ``intent``.
    intent: str | None = None
    #: An extension's chat keyword (``harness``), its words in ``text``.
    command: str | None = None
    #: ``watch`` or ``unwatch``; the question or target is ``text``.
    watch: str | None = None
    #: ``always`` (``@web``) or ``off`` (``@noweb``): web research for this answer.
    web: str | None = None
    #: ``on`` / ``off`` / ``status``: ``@web on`` alone, the region's default.
    web_switch: str | None = None

    @property
    def any(self) -> bool:
        return bool(self.used)

    def as_dict(self) -> dict[str, object]:
        return {
            "used": list(self.used),
            "unknown": self.unknown,
            "form": self.form,
            "depth": self.depth,
            "visual": self.visual,
            "search": self.search,
            # Only when a scope keyword was read: the payload is unchanged otherwise.
            **({"scope": self.scope} if self.scope else {}),
            **({"exclude": list(self.exclude)} if self.exclude else {}),
            **({"remove": list(self.remove)} if self.remove is not None else {}),
            **({"intent": self.intent} if self.intent else {}),
            **({"command": self.command} if self.command else {}),
            **({"watch": self.watch} if self.watch else {}),
            **({"web": self.web} if self.web else {}),
            **({"web_switch": self.web_switch} if self.web_switch else {}),
        }


def read(question: str) -> Directives:
    """The keywords leading ``question``. Pure; never raises."""

    text, used, scope, exclude = _read_scope(question or "")
    found: dict[str, object] = {}
    unknown = None
    while True:
        matched = _LEADING.match(text)
        if not matched:
            break
        name = matched.group("name").lower()
        if name == INVENTORY_KEYWORD:
            # Left in the text: `assistant.inventory` reads it wherever it is.
            found.setdefault("inventory", "")
            break
        keyword = _BY_NAME.get(name) or _shape(name) or _extension_keyword(name)
        if keyword is None:
            unknown = f"@{name}"
            break
        used.append(f"@{keyword.name}")
        text = text[matched.end() :]
        if keyword.kind == "inventory":
            found["inventory"] = keyword.value
            break
        if keyword.kind == "search":
            found["search"] = True
            break
        if keyword.kind == "remove":
            found["remove"] = removal_names(text)
            break
        if keyword.kind == "command":
            found["command"] = keyword.name
            break
        if keyword.kind == "watch":
            found["watch"] = keyword.value
            break
        if keyword.kind == "web":
            switch = text.strip().lower().rstrip(".!")
            if keyword.value == "always" and switch in WEB_SWITCHES:
                found["web_switch"] = switch
                text = ""
                break
            found["web"] = keyword.value
            continue
        if keyword.kind == "form":
            found["form"] = keyword.value
            if keyword.value == "brief":
                found["depth"] = "short"
        elif keyword.kind == "depth":
            found["depth"] = keyword.value
        elif keyword.kind == "visual":
            found["visual"] = keyword.value
        elif keyword.kind == "intent":
            found["intent"] = keyword.value
    return Directives(
        text=text.strip(),
        used=tuple(used),
        unknown=unknown,
        inventory=found.get("inventory"),  # type: ignore[arg-type]
        search=bool(found.get("search")),
        form=found.get("form"),  # type: ignore[arg-type]
        depth=found.get("depth"),  # type: ignore[arg-type]
        visual=found.get("visual"),  # type: ignore[arg-type]
        scope=scope,
        exclude=exclude,
        remove=found.get("remove"),  # type: ignore[arg-type]
        intent=found.get("intent"),  # type: ignore[arg-type]
        command=found.get("command"),  # type: ignore[arg-type]
        watch=found.get("watch"),  # type: ignore[arg-type]
        web=found.get("web"),  # type: ignore[arg-type]
        web_switch=found.get("web_switch"),  # type: ignore[arg-type]
    )


def removal_names(text: str) -> tuple[str, ...]:
    """The documents ``@remove`` names: comma-separated, quoted when they hold
    a comma or a space; ``a.md b.md`` is two names when every word looks like a
    file (a dot or a slash), and one name otherwise."""

    raw = (text or "").strip()
    if not raw:
        return ()
    parts = [
        part.strip().strip("\"'“”").strip()
        for part in re.findall(r"\"[^\"]*\"|'[^']*'|“[^”]*”|[^,]+", raw)
    ]
    names = [part for part in parts if part]
    if len(names) == 1 and not re.search(r"[\"'“]", raw):
        words = names[0].split()
        if len(words) > 1 and all(re.search(r"[./]", word) for word in words):
            names = words
    return tuple(dict.fromkeys(names))


def _read_scope(text: str) -> tuple[str, list[str], str | None, tuple[str, ...]]:
    """Take the scope keywords out of ``text``, wherever they are."""

    used: list[str] = []
    scope: str | None = None
    exclude: list[str] = []

    def take(matched: re.Match[str]) -> str:
        nonlocal scope
        keyword = _BY_NAME[matched.group("name").lower()]
        if f"@{keyword.name}" not in used:
            used.append(f"@{keyword.name}")
        if keyword.value == "exclude":
            raw = (matched.groupdict().get("arg") or "").strip()
            exclude.extend(
                part.strip().strip("\"'“”").strip()
                for part in re.findall(r'"[^"]*"|\'[^\']*\'|“[^”]*”|[^,]+', raw)
                if part.strip().strip("\"'“”").strip()
            )
        else:
            # The narrower wins: `@dir @current` asks about one document.
            scope = "document" if "document" in {scope, keyword.value} else keyword.value
        return " "

    cleaned = _SCOPE_FLAG.sub(take, _SCOPE_EXCLUDE.sub(take, text))
    if not used:
        return text, [], None, ()
    # `@exclude a.md, what changed` leaves the comma that separated them.
    text = " ".join(cleaned.split()).lstrip(",;: ")
    return text, used, scope, tuple(dict.fromkeys(exclude))


def inventory_form(question: str) -> str:
    """``question`` with a leading index keyword spelled as ``@pheasant``.

    ``@doc deploy.md`` is ``@pheasant document deploy.md``; anything else is
    returned unchanged. ``assistant.inventory`` reads the result, which keeps
    one reader for both spellings, history included.
    """

    directives = read(question)
    if directives.inventory:
        return f"@{INVENTORY_KEYWORD} {directives.inventory} {directives.text}".strip()
    return question or ""


def form_instruction(form: str | None) -> str:
    return FORM_INSTRUCTIONS.get(str(form or ""), "")


def extension_keywords() -> tuple[Keyword, ...]:
    """Installed extensions' chat keywords, less any name a built-in already has."""

    try:
        from pheasant.extensions import installed_extensions
    except Exception:  # noqa: BLE001 - no extensions is the standalone default
        return ()
    try:
        extensions = installed_extensions()
    except Exception:  # noqa: BLE001 - a broken extension never breaks the chat
        return ()
    found = []
    for extension in extensions:
        for command in extension.chat_commands:
            if command.name in _BY_NAME or _shape(command.name):
                continue
            aliases = tuple(
                alias for alias in command.aliases if alias not in _BY_NAME and not _shape(alias)
            )
            found.append(
                Keyword(
                    command.name,
                    "command",
                    extension.id,
                    command.summary,
                    command.example,
                    aliases,
                    group="Extensions",
                )
            )
    return tuple(found)


def _extension_keyword(name: str) -> Keyword | None:
    for keyword in extension_keywords():
        if name == keyword.name or name in keyword.aliases:
            return keyword
    return None


def help_rows() -> list[tuple[str, list[Keyword]]]:
    """The keywords grouped for a help answer, in declaration order."""

    groups: dict[str, list[Keyword]] = {}
    for keyword in (*KEYWORDS, *extension_keywords()):
        groups.setdefault(keyword.group, []).append(keyword)
    return list(groups.items())


def catalog() -> list[dict[str, object]]:
    """Every keyword, for a client that offers them as you type."""

    return [
        {
            "keyword": f"@{keyword.name}",
            "aliases": [f"@{alias}" for alias in keyword.aliases],
            "kind": keyword.kind,
            "group": keyword.group,
            "summary": keyword.summary,
            "example": keyword.example,
            "anywhere": keyword.name == INVENTORY_KEYWORD or keyword.kind == "scope",
        }
        for keyword in (*KEYWORDS, *extension_keywords())
    ]


def keyword_catalog(settings: object) -> list[dict[str, object]]:
    """:func:`catalog`, less what ``assistant`` settings turned off."""

    inventory_on = str(getattr(getattr(settings, "inventory", None), "mode", "auto")) != "off"
    first_words = getattr(settings, "keywords", True) is not False
    return [
        row
        for row in catalog()
        if (row["kind"] != "inventory" or inventory_on)
        and (row["keyword"] == f"@{INVENTORY_KEYWORD}" or first_words)
    ]


def known(name: str) -> bool:
    """Whether ``@name`` is a keyword (a live source's @key must not be one)."""

    word = (name or "").lower()
    return (
        word == INVENTORY_KEYWORD
        or word in _BY_NAME
        or _shape(word) is not None
        or _extension_keyword(word) is not None
    )


def _shape(name: str) -> Keyword | None:
    kind = normalize_kind(name)
    if kind and kind != "table":
        return Keyword(kind, "visual", kind, f"A {kind} diagram.", f"@{kind}")
    return None
