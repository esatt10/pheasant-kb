"""Named technologies, usage evidence, and passive website fingerprints."""

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from importlib.resources import files

from pheasant_gtm.catalog import TechnologyWatch, words


def _load(name: str) -> dict:
    return json.loads(files("pheasant_gtm").joinpath(name).read_text(encoding="utf-8"))


# The first spelling is the display name. Later spellings normalize common aliases.
# Two tiers: "core" is curated by hand, with case and context rules per alias;
# "extended" is built from the O*NET software catalog (its attribution is in
# the file) and holds every name the core tier does not.
_CATALOG = _load("technology_catalog.json")
EXTENDED_CATALOG = _load("technology_catalog_extended.json")
TIERS = ("core", "extended")
_FAMILIES: dict[str, list[str]] = {}
TECHNOLOGY_TIER: dict[str, str] = {}
for _tier, _source in (("core", _CATALOG), ("extended", EXTENDED_CATALOG)):
    for _family, _items in _source["families"].items():
        _FAMILIES.setdefault(_family, [])
        for _item in _items:
            if _item.split("|")[0] in TECHNOLOGY_TIER:
                raise ValueError(f"technology named twice: {_item.split('|')[0]!r}")
            TECHNOLOGY_TIER[_item.split("|")[0]] = _tier
            _FAMILIES[_family].append(_item)
FAMILIES = tuple(_FAMILIES)
TECHNOLOGY_CATEGORY = {
    item.split("|")[0]: family for family, items in _FAMILIES.items() for item in items
}
_EXTENDED_ALIASES = frozenset(
    alias
    for items in EXTENDED_CATALOG["families"].values()
    for item in items
    for alias in item.split("|")
)
# Every extended spelling is matched as written: O*NET names products, and a
# lowercase "concur" or "canvas" is a word.
_CASE_SENSITIVE = frozenset(_CATALOG["case_sensitive"]) | _EXTENDED_ALIASES
# Spellings that are also ordinary words or initials are admitted only with
# corroborating context near the mention (see the catalog's requires_context).
_REQUIRES_CONTEXT = {
    alias: re.compile(pattern) for alias, pattern in _CATALOG.get("requires_context", {}).items()
}
# A one-word extended name ("Concur", "KINGDOM", "Planstone") is a product only
# where the text is talking about software.
_SOFTWARE_CONTEXT = re.compile(
    r"(?i:software|platform|\bsuite\b|\btools?\b|application|\bapps?\b|\bSaaS\b|module|"
    r"proficien|experience (?:with|in|using)|knowledge of|familiar|licen[cs]e|"
    r"integrat|install|deploy|database|developer|programming)"
)
for _alias in _EXTENDED_ALIASES:
    if " " not in _alias:
        _REQUIRES_CONTEXT.setdefault(_alias, _SOFTWARE_CONTEXT)
_ALIASES = sorted(
    (
        (alias, names.split("|")[0])
        for items in _FAMILIES.values()
        for names in items
        for alias in names.split("|")
    ),
    key=lambda item: -len(item[0]),
)
SPELLINGS = {
    item.split("|")[0]: tuple(item.split("|")[1:]) for items in _FAMILIES.values() for item in items
}


@dataclass(frozen=True)
class Scope:
    """The catalogued technologies one run looks for. ``None``: all of them."""

    names: frozenset[str] | None = None
    aliases: frozenset[int] | None = None
    digest: str = "all"

    def admits(self, name: str) -> bool:
        return self.names is None or name in self.names


ALL = Scope()


def scope_for(names: frozenset[str]) -> Scope:
    digest = hashlib.sha256(json.dumps(sorted(names)).encode("utf-8")).hexdigest()[:16]
    aliases = frozenset(index for index, (_, name) in enumerate(_ALIASES) if name in names)
    return Scope(names=names, aliases=aliases, digest=digest)


# Families whose entries are methods and architectures (data mesh, gradient
# boosting, retrieval-augmented generation) rather than products a company runs.
PRACTICE_FAMILIES = frozenset(_CATALOG.get("practice_families", ()))
TECHNOLOGY_KIND = {
    name: "practice" if family in PRACTICE_FAMILIES else "product"
    for name, family in TECHNOLOGY_CATEGORY.items()
}
_WORD = re.compile(r"\w+")
# Characters that join an alias to a longer word: "enterprise‑scale AI" (a
# non-breaking hyphen) is not Scale AI.
JOINERS = r"\w\-‐‑"


def _alias_regex(alias: str) -> re.Pattern:
    pattern = re.escape(alias)
    if alias not in _CASE_SENSITIVE:
        pattern = f"(?i:{pattern})"
    return re.compile(rf"(?<![{JOINERS}]){pattern}(?![{JOINERS}])")


# Aliases keyed by their first word. One alternation over two thousand aliases
# cost ~0.2 ms per character of text (65 s for 100 pages); looking up each word
# of a passage and trying only the aliases that start with it is the same
# answer at a fraction of the cost.
#
# The cost is per word of text and per alias sharing that word, never per
# catalogued alias: ten thousand names cost what two thousand did. Patterns
# compile on first use, so a process pays only for the words its pages hold.
_BY_FIRST_WORD: dict[str, list[tuple[int, int, str | None]]] = defaultdict(list)
for _index, (_alias, _) in enumerate(_ALIASES):
    _first = _WORD.search(_alias)
    if _first is None:
        raise ValueError(f"technology alias without a word character: {_alias!r}")
    # A case-sensitive alias is a literal: ``startswith`` plus the two joiner
    # checks is the same test as its pattern, without a regex call per word.
    _literal = _alias if _alias in _CASE_SENSITIVE else None
    _BY_FIRST_WORD[_first[0].lower()].append((_index, _first.start(), _literal))
_PATTERNS: dict[int, re.Pattern] = {}
_JOINER = re.compile(rf"[{JOINERS}]")


def _match_end(index: int, literal: str | None, passage: str, start: int) -> int | None:
    if literal is None:
        pattern = _PATTERNS.get(index)
        if pattern is None:
            pattern = _PATTERNS[index] = _alias_regex(_ALIASES[index][0])
        match = pattern.match(passage, start)
        return match.end() if match else None
    if not passage.startswith(literal, start):
        return None
    end = start + len(literal)
    if start and _JOINER.match(passage, start - 1):
        return None
    if end < len(passage) and _JOINER.match(passage, end):
        return None
    return end


def _alias_matches(
    passage: str, allowed: frozenset[int] | None = None
) -> list[tuple[int, int, int]]:
    """``(start, end, alias index)`` of every catalogued alias in ``passage``.

    Exactly what one alternation of every alias, longest first, finds: at each
    position the longest alias wins, and matches never overlap. ``allowed``
    narrows the alternation to the selected aliases, so a technology left out
    of a selection neither matches nor hides a shorter one that was kept.
    """
    best: dict[int, tuple[int, int]] = {}
    for word in _WORD.finditer(passage):
        for index, offset, literal in _BY_FIRST_WORD.get(word[0].lower(), ()):
            if allowed is not None and index not in allowed:
                continue
            start = word.start() - offset
            if start < 0 or (start in best and best[start][0] <= index):
                continue
            if (end := _match_end(index, literal, passage, start)) is not None:
                best[start] = (index, end)
    found, cursor = [], 0
    for start in sorted(best):
        if start < cursor:
            continue
        index, end = best[start]
        found.append((start, end, index))
        cursor = end
    return found


_HIRING = re.compile(
    r"\b(?:experience|proficiency|familiarity|expertise|qualifications?|requirements?|"
    r"required|preferred|skills?|knowledge of|you will|hands.on|work with|build and maintain)\b",
    re.I,
)
_CHANGE = re.compile(
    r"\b(?:migrat\w+|roll(?:ing)? out|adopt\w+|implement\w+|evaluat\w+|pilot\w*|moderniz\w+|"
    r"transition(?:ing)? to)\b",
    re.I,
)
_INTEGRATION = re.compile(
    r"\b(?:integrat\w*|compatib\w*|connector|supports?|works with|for customers|for clients)\b",
    re.I,
)
_INTERNAL = re.compile(
    r"\b(?:we (?:use|run|operate|deploy|build|rely on)|our (?:internal|production|engineering|"
    r"infrastructure|stack)|running in production|our teams use)\b",
    re.I,
)
_PRODUCT = re.compile(
    r"(?:^|/)(?:docs?|documentation|developers?|integrations?|products?|platform|solutions?|app)(?:/|$)",
    re.I,
)
_TECHNICAL = re.compile(
    r"\b(?:engineering|developer|architecture|integrations?|technology|technical|"
    r"documentation|customer stories|case stud(?:y|ies)|enterprise resource planning|"
    r"warehouse management|warehouse execution|transportation management|supply chain planning|"
    r"order management|manufacturing execution|industrial automation|"
    r"product lifecycle management|clinical systems|core banking|field service|"
    r"operations research|mathematical optimi[sz]ation|workflow automation|"
    r"robotic process automation|machine learning|generative ai|artificial intelligence|"
    r"data science|data platform|data governance|data architecture|data engineering|"
    r"analytics platform)\b",
    re.I,
)

# The applicant tracking system serving a verified posting is a technology the
# employer runs, observed rather than claimed.
_ATS_TECHNOLOGY = {
    "Workday": "Workday Recruiting",
    "Oracle Recruiting": "Oracle Recruiting Cloud",
    "SAP SuccessFactors": "SAP SuccessFactors Recruiting",
    "Eightfold": "Eightfold AI",
    "UKG Pro": "UKG Pro Recruiting",
}


def hiring_platform(ats: str | None) -> str | None:
    """Catalogued name of the platform a job posting was served from."""
    if not ats:
        return None
    name = _ATS_TECHNOLOGY.get(ats, ats)
    return name if name in TECHNOLOGY_CATEGORY else None


RELATIONS = {
    "internal_use",
    "change_in_progress",
    "hiring",
    "product_or_integration",
    "mentioned",
    "public_website",
    "hiring_platform",
}

_MCP_PROTOCOL = re.compile(
    r"(?:model context protocol\s*\(\s*MCP\b|\bMCP\s*\(\s*model context protocol)", re.I
)
_MCP_MARKET = re.compile(
    r"(?:market clearing pric(?:e|es)\s*\(\s*MCP\b|\bMCP\s*\(\s*market clearing pric(?:e|es))", re.I
)
_MCP_MARKET_CONTEXT = re.compile(
    r"\b(?:spin MCP|MCP payments?|LMP|day.ahead market|market clearing|ancillary services)\b"
    r"|\$/MWh",
    re.I,
)
_MCP_PROTOCOL_CONTEXT = re.compile(
    r"\b(?:MCP (?:servers?|clients?|tools?|connectors?)|agent tool calling"
    r"|Model Context Protocol)\b",
    re.I,
)
_TICKER = re.compile(r"\b(?:NYSE|NASDAQ|Nasdaq|AMEX|TSX|LSE|OTC|IDX|ticker)\s*:\s*$")
_NEGATED = re.compile(r"\b(?:do(?:es)? not use|no longer use|replaced|not required)\b", re.I)
_AMBIGUOUS = {"go", "spark", "snowflake", "teams", "amos", "cdf", "workday"}
_SCIENCE = re.compile(r"\b(?:snowflake|snowflakes) (?:patterns?|crystals?)\b", re.I)
_SPECIAL_RELATIONS = (
    ("competitor_mention", r"\b(?:competitor|competes with|alternative to)\b"),
    ("partners_with", r"\b(?:partnered with|partnership with|we partner with)\b"),
    ("sells_or_resells", r"\b(?:resell\w*|we sell|we distribute|authorized reseller)\b"),
    ("integrates_with", r"\b(?:integrates with|integration with|connector for|compatible with)\b"),
)


def _admissible(passage: str, start: int, end: int, alias: str, window: str) -> bool:
    """Whether a context-guarded alias is meant as the technology here."""
    if len(alias) == 1:
        before = passage[start - 1] if start else ""
        after = passage[end] if end < len(passage) else ""
        # R&D, AT&T, initials ("John R. Smith"), registered marks "(R)", "(C)".
        if before == "&" or after in {"&", ".", "'", "’"} or (before, after) == ("(", ")"):
            return False
    # A ticker symbol, "(NYSE: R)", names a listed company, never a technology.
    if _TICKER.search(passage[max(0, start - 24) : start]):
        return False
    guard = _REQUIRES_CONTEXT.get(alias)
    if guard is None:
        return True
    # The alias itself must not satisfy its own context requirement.
    surround = window.replace(passage[start:end], " ", 1)
    return bool(guard.search(surround))


def relationship(window: str, *, kind: str, path: str, first_party: bool) -> tuple[str, str]:
    if _NEGATED.search(window):
        return "mentioned", "mentioned"
    if kind == "jobs":
        return ("hiring", "hiring_for") if _HIRING.search(window) else ("mentioned", "mentioned")
    if first_party:
        if _CHANGE.search(window) and re.search(r"\b(?:we|our)\b", window, re.I):
            return "change_in_progress", "evaluating_or_migrating"
        for code, pattern in _SPECIAL_RELATIONS:
            if re.search(pattern, window, re.I):
                return "product_or_integration", code
        if re.search(
            r"\b(?:we develop|we build|we maintain the open.source project)\b", window, re.I
        ):
            return "product_or_integration", "builds"
        if _INTERNAL.search(window):
            return "internal_use", "uses"
        if _INTEGRATION.search(window) or _PRODUCT.search(path):
            return "product_or_integration", "mentioned"
    return "mentioned", "mentioned"


def watch_index(entries: list[TechnologyWatch]) -> dict:
    index = defaultdict(list)
    for entry in entries:
        for label in {entry.name, *entry.aliases}:
            tokens = tuple(words(label).split())
            if tokens:
                index[tokens[0]].append((tokens, entry))
    return index


def _watch_mentions(passage: str, index: dict) -> dict:
    return {
        entry.name: entry
        for choices in watch_matches(passage, index).values()
        if len(choices) == 1
        for entry in choices.values()
    }


def watch_matches(passage: str, index: dict) -> dict:
    tokens = words(passage).split()
    statement = f" {' '.join(tokens)} "
    matches = defaultdict(dict)
    for start, term in enumerate(tokens):
        for alias, entry in index.get(term, ()):
            if tuple(tokens[start : start + len(alias)]) != alias:
                continue
            label = " ".join(alias)
            if any(f" {words(hint)} " in statement for hint in entry.negative_context):
                continue
            requires_context = len(label) <= 3 or label in _AMBIGUOUS or label != words(entry.name)
            if requires_context and not any(
                words(hint) != label and f" {words(hint)} " in statement for hint in entry.context
            ):
                # A longer unambiguous alias such as an official product spelling
                # can link on its own. Short and generic aliases need context.
                if len(alias) < 2 or label in _AMBIGUOUS or entry.context:
                    continue
            matches[alias][entry.catalog_id or entry.name] = entry
    return matches


def linked_technologies(
    passage: str,
    *,
    kind: str,
    path: str,
    first_party: bool,
    document: str | None = None,
    watch: dict | None = None,
    scope: Scope = ALL,
) -> dict[str, dict]:
    result = {}
    for start, end, index in _alias_matches(passage, scope.aliases):
        alias, name = _ALIASES[index]
        window = passage[max(0, start - 120) : end + 65]
        if alias == "MCP":
            full = document or passage
            market = _MCP_MARKET.search(full)
            protocol = _MCP_PROTOCOL.search(full)
            if market or (
                not protocol
                and (_MCP_MARKET_CONTEXT.search(window) or not _MCP_PROTOCOL_CONTEXT.search(window))
            ):
                continue
        if alias.casefold() == "snowflake" and _SCIENCE.search(window):
            continue
        if not _admissible(passage, start, end, alias, window):
            continue
        legacy, relation = relationship(window, kind=kind, path=path, first_party=first_party)
        result.setdefault(
            name,
            {
                "legacy": legacy,
                "relation": relation,
                "category": TECHNOLOGY_CATEGORY[name],
                "catalog_id": words(name).replace(" ", "-"),
                "kind": TECHNOLOGY_KIND[name],
                "tier": TECHNOLOGY_TIER[name],
            },
        )
    if watch:
        for name, entry in _watch_mentions(passage, watch).items():
            if name in result:
                continue
            legacy, relation = relationship(passage, kind=kind, path=path, first_party=first_party)
            result[name] = {
                "legacy": legacy,
                "relation": relation,
                "category": entry.category,
                "catalog_id": entry.catalog_id or words(name).replace(" ", "-"),
                "kind": "product",
                "tier": "watch_list",
            }
    return result


def technologies(
    passage: str, *, kind: str, path: str, first_party: bool, document: str | None = None
) -> dict[str, str]:
    return {
        name: item["legacy"]
        for name, item in linked_technologies(
            passage, kind=kind, path=path, first_party=first_party, document=document
        ).items()
    }


def technical_link(path: str, label: str) -> bool:
    return bool(_PRODUCT.search(path) or _TECHNICAL.search(path.replace("-", " ") + " " + label))


_WEB_MARKERS = {
    "Next.js": ("/_next/static/", "__next_data__"),
    "Nuxt": ("/_nuxt/", "__nuxt_data__"),
    "Gatsby": ("gatsby-script", "gatsby-focus-wrapper"),
    "WordPress": ("/wp-content/", "/wp-includes/", "wordpress"),
    "Drupal": ("/core/misc/drupal", "drupalsettings", "drupal"),
    "Shopify": ("cdn.shopify.com/", "shopify"),
    "Webflow": ("webflow.js", "webflow"),
    "Google Tag Manager": ("googletagmanager.com/gtm.js", "googletagmanager.com/ns.html"),
    "Google Analytics": ("google-analytics.com/analytics.js", "googletagmanager.com/gtag/js?"),
    "Adobe Experience Platform": ("assets.adobedtm.com/",),
    "HubSpot Tracking Code": ("js.hs-scripts.com/", "js.hs-analytics.net/"),
    "Marketo Munchkin": ("munchkin.marketo.net/",),
    "Segment Analytics": ("cdn.segment.com/analytics.js/",),
    "Pendo": ("cdn.pendo.io/agent/",),
    "Hotjar": ("static.hotjar.com/",),
    "OneTrust": ("cdn.cookielaw.org/", "cdn.onetrust.com/"),
    "Cookiebot": ("consent.cookiebot.com/",),
    "Intercom Messenger": ("widget.intercom.io/",),
    "Zendesk Web Widget": ("static.zdassets.com/ekr/",),
    # Content management and commerce platforms.
    "Adobe Experience Manager": ("/etc.clientlibs/", "/etc/designs/", "/content/dam/"),
    "Sitecore": ("/-/media/", "/sitecore/", "sitecore"),
    "Contentful": ("images.ctfassets.net/", "assets.ctfassets.net/"),
    "Squarespace": ("static1.squarespace.com/", "squarespace"),
    "Wix": ("static.wixstatic.com/", "static.parastorage.com/"),
    "Salesforce Commerce Cloud": ("/on/demandware.store/", "demandware.static/"),
    "BigCommerce": ("cdn11.bigcommerce.com/",),
    "Salesforce Experience Cloud": ("/sfsites/",),
    "Vercel": ("/_vercel/",),
    # Delivery, security and front-end libraries.
    "Cloudflare": ("/cdn-cgi/",),
    "Akamai": ("akamaihd.net/", "/akam/13/"),
    "Google reCAPTCHA": ("google.com/recaptcha/", "gstatic.com/recaptcha/"),
    "hCaptcha": ("hcaptcha.com/1/api.js",),
    "jQuery": ("jquery.min.js", "/jquery-", "code.jquery.com/"),
    "Bootstrap": ("bootstrap.min.css", "bootstrap.min.js", "bootstrap.bundle"),
    # Analytics, experimentation and session replay.
    "Adobe Analytics": ("appmeasurement", "/b/ss/"),
    "Tealium": ("tags.tiqcdn.com/",),
    "Microsoft Clarity": ("clarity.ms/tag/",),
    "Optimizely": ("cdn.optimizely.com/",),
    "VWO": ("dev.visualwebsiteoptimizer.com/",),
    "Dynamic Yield": ("cdn.dynamicyield.com/",),
    "FullStory": ("edge.fullstory.com/", "fullstory.com/s/fs.js"),
    "Heap": ("cdn.heapanalytics.com/",),
    "Mixpanel": ("cdn.mxpnl.com/",),
    "Amplitude": ("cdn.amplitude.com/",),
    "Crazy Egg": ("script.crazyegg.com/",),
    "Qualtrics": ("siteintercept.qualtrics.com/",),
    # Advertising and account-based marketing.
    "Meta Pixel": ("/fbevents.js",),
    "LinkedIn Insight Tag": ("snap.licdn.com/li.lms-analytics/",),
    "Microsoft Advertising UET": ("bat.bing.com/bat.js",),
    "Google Ads": ("googleadservices.com/pagead/", "googleads.g.doubleclick.net/"),
    "6sense": ("j.6sc.co/",),
    "Demandbase": ("tag.demandbase.com/",),
    "ZoomInfo WebSights": ("ws.zoominfo.com/", "js.zi-scripts.com/"),
    "Clearbit Reveal": ("tag.clearbitscripts.com/",),
    # Marketing automation, forms, chat and in-app guidance.
    "HubSpot Forms": ("js.hsforms.net/",),
    "Salesforce Account Engagement": ("pi.pardot.com/", "cdn.pardot.com/"),
    "Oracle Eloqua": ("img.en25.com/", "elqcfg.min.js"),
    "Dynamics 365 Customer Insights": ("mkt.dynamics.com/",),
    "Klaviyo": ("static.klaviyo.com/",),
    "Drift": ("js.driftt.com/",),
    "LiveChat": ("cdn.livechatinc.com/",),
    "Salesforce Embedded Service": ("service.force.com/embeddedservice",),
    "WalkMe": ("cdn.walkme.com/",),
    "Gainsight PX": ("web-sdk.aptrinsic.com/",),
    "TrustArc": ("consent.trustarc.com/",),
    "Osano": ("cmp.osano.com/",),
    "Vidyard": ("play.vidyard.com/",),
    "Wistia": ("fast.wistia.com/", "fast.wistia.net/"),
    # Real-user monitoring shows the observability vendor.
    "Datadog RUM": ("datadoghq-browser-agent.com/",),
    "New Relic Browser": ("js-agent.newrelic.com/",),
    "Sentry Browser SDK": ("browser.sentry-cdn.com/",),
    "Dynatrace RUM": ("/ruxitagentjs",),
}
WEB_TECHNOLOGY = frozenset(_WEB_MARKERS)
# Exact spelling first: "React" (a framework) and "ReAct" (an agent pattern)
# differ only in case. A spelling with no exact entry takes the first alias
# that folds to it, products before practices.
_EXACT = {alias: label for alias, label in _ALIASES}
_EXACT.update((name, name) for name in WEB_TECHNOLOGY)
_CANONICAL: dict[str, str] = {}
for _alias, _label in sorted(_ALIASES, key=lambda item: TECHNOLOGY_KIND[item[1]] == "practice"):
    _CANONICAL.setdefault(_alias.casefold(), _label)
_CANONICAL.update((name.casefold(), name) for name in WEB_TECHNOLOGY)


def canonical_name(value: str) -> str:
    value = value.strip()
    return _EXACT.get(value) or _CANONICAL.get(value.casefold(), value)


def logo_technology(label: str) -> str | None:
    """The catalogued product a logo names, only when the whole label is one
    of its spellings: a banner of platform logos is an explicit statement
    with no words to read, and a partial match on a filename is a guess."""

    key = " ".join(label.split()).casefold()
    name = _CANONICAL.get(key)
    if (
        name is None
        or len(key) <= 2
        or key == "go"
        or name in WEB_TECHNOLOGY
        or TECHNOLOGY_KIND.get(name) != "product"
    ):
        return None
    return name


def website_markers(resources: list[str]) -> list[str]:
    values = [value.casefold() for value in resources]
    return [
        name
        for name, markers in _WEB_MARKERS.items()
        if any(
            marker in value
            if len(marker) > 12 or "/" in marker
            else marker == value.split(" ", 1)[0]
            for marker in markers
            for value in values
        )
    ]
