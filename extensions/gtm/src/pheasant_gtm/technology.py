"""Named technologies, usage evidence, and passive website fingerprints."""

import json
import re
from collections import defaultdict
from importlib.resources import files

from pheasant_gtm.catalog import TechnologyWatch, words

# The first spelling is the display name. Later spellings normalize common aliases.
_CATALOG = json.loads(
    files("pheasant_gtm").joinpath("technology_catalog.json").read_text(encoding="utf-8")
)
_FAMILIES = _CATALOG["families"]
TECHNOLOGY_CATEGORY = {
    item.split("|")[0]: family for family, items in _FAMILIES.items() for item in items
}
_CASE_SENSITIVE = frozenset(_CATALOG["case_sensitive"])
_ALIASES = sorted(
    (
        (alias, names.split("|")[0])
        for items in _FAMILIES.values()
        for names in items
        for alias in names.split("|")
    ),
    key=lambda item: -len(item[0]),
)


def _alias_pattern(index: int, alias: str) -> str:
    pattern = re.escape(alias)
    if alias not in _CASE_SENSITIVE:
        pattern = f"(?i:{pattern})"
    return rf"(?<![\w-])(?P<p{index}>{pattern})(?![\w-])"


_MATCH = re.compile("|".join(_alias_pattern(i, alias) for i, (alias, _) in enumerate(_ALIASES)))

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
    r"robotic process automation|machine learning|generative ai)\b",
    re.I,
)

RELATIONS = {
    "internal_use",
    "change_in_progress",
    "hiring",
    "product_or_integration",
    "mentioned",
    "public_website",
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
_NEGATED = re.compile(r"\b(?:do(?:es)? not use|no longer use|replaced|not required)\b", re.I)
_AMBIGUOUS = {"go", "spark", "snowflake", "teams", "amos", "cdf", "workday"}
_SCIENCE = re.compile(r"\b(?:snowflake|snowflakes) (?:patterns?|crystals?)\b", re.I)
_SPECIAL_RELATIONS = (
    ("competitor_mention", r"\b(?:competitor|competes with|alternative to)\b"),
    ("partners_with", r"\b(?:partnered with|partnership with|we partner with)\b"),
    ("sells_or_resells", r"\b(?:resell\w*|we sell|we distribute|authorized reseller)\b"),
    ("integrates_with", r"\b(?:integrates with|integration with|connector for|compatible with)\b"),
)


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
) -> dict[str, dict]:
    result = {}
    for match in _MATCH.finditer(passage):
        alias, name = _ALIASES[int(match.lastgroup[1:])]
        window = passage[max(0, match.start() - 120) : match.end() + 65]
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
        legacy, relation = relationship(window, kind=kind, path=path, first_party=first_party)
        result.setdefault(
            name,
            {
                "legacy": legacy,
                "relation": relation,
                "category": TECHNOLOGY_CATEGORY[name],
                "catalog_id": words(name).replace(" ", "-"),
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
}
WEB_TECHNOLOGY = frozenset(_WEB_MARKERS)
_CANONICAL = {alias.casefold(): label for alias, label in _ALIASES}
_CANONICAL.update((name.casefold(), name) for name in WEB_TECHNOLOGY)


def canonical_name(value: str) -> str:
    value = value.strip()
    return _CANONICAL.get(value.casefold(), value)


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
