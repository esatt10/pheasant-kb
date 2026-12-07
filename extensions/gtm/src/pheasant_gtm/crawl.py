"""Deterministic page coverage and URL grouping for the GTM frontier."""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import unquote, urlsplit

# A page type has an initial target, then competes for the remaining budget.
TARGETS = {
    "home": 1,
    "about": 2,
    "leadership": 1,
    "products": 2,
    "customers": 1,
    "careers": 1,
    "posting": 4,
    "investors": 1,
    "newsroom": 1,
    "release": 3,
    "contact": 1,
    "pricing": 1,
    "partners": 1,
    "trust": 1,
    "docs": 1,
    "esg": 1,
    "legal": 1,
}
_REQUIRED = {
    "home",
    "about",
    "leadership",
    "products",
    "customers",
    "careers",
    "posting",
    "investors",
    "newsroom",
    "release",
    "contact",
}
_SECTIONS = {
    "leadership": {"leadership", "executive-team", "management-team", "our-team", "governance"},
    "customers": {"customers", "clients", "case-studies", "customer-stories", "testimonials"},
    "contact": {"contact", "contact-us", "locations"},
    "pricing": {"pricing", "plans"},
    "partners": {"partner", "partners", "alliances"},
    "trust": {"trust", "security", "compliance", "trust-center"},
    "esg": {"esg", "sustainability", "social-responsibility"},
    "legal": {"legal", "privacy", "terms", "imprint"},
    "docs": {"docs", "documentation", "developers", "support", "technology"},
    "investors": {
        "investor",
        "investors",
        "investor-relations",
        "annual-report",
        "annual-reports",
        "financials",
        "regulatory-filings",
        "10-k",
        "10-q",
    },
    "products": {"product", "products", "solution", "solutions", "services", "offerings", "apps"},
    "about": {"about", "about-us", "company", "who-we-are", "our-company", "meet-us"},
}
_ARCHIVE = re.compile(
    r"(?:^|[-_])(?:meetings?|minutes|agendas?|committees?|task[-_]forces?)(?:[-_]|$)"
)
_JOBS = {"careers", "career", "jobs", "job", "vacancies", "open-positions", "work-with-us"}
_NEWS = {"news", "newsroom", "media-center", "press", "press-releases", "news-releases"}
_GUID = r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
_VARIABLE = re.compile(rf"{_GUID}|(?<![a-z])\d+(?![a-z])")
_YEAR = re.compile(r"(?<!\d)(20[0-9]{2})(?:[-_/](0[1-9]|1[0-2]))?(?!\d)")


def _segments(address: str) -> list[str]:
    return [unquote(part).casefold() for part in urlsplit(address).path.split("/") if part]


def jobs_sitemap(address: str) -> bool:
    return bool(
        re.search(
            r"(?:^|[^a-z])(?:job|jobs|jobpostings|careers|vacancies)(?:[^a-z]|$)",
            urlsplit(address).path.casefold(),
        )
    )


# Languages a site's first path segment names ("/de/", "/de-de/", "/us-en/").
# A bare segment is read as a language only where it is rarely anything else,
# so "/it/", "/hr/", "/id/" and "/no/" stay ordinary paths.
_BARE_LANGUAGES = frozenset(
    (
        "ar bg cs da de el en es et fi fr he hu ja ko lt lv nb nl pl pt ro ru sk sl sv tr uk vi zh"
    ).split()
)
_LANGUAGES = _BARE_LANGUAGES | {"hr", "id", "it", "ms", "no", "th", "hi", "sr"}


def languages(address: str) -> frozenset[str]:
    """The languages a URL's first path segment can name, empty when it names none.

    "de-de" is German and "us-en" English, and a pair of two languages
    ("no-en") is either, because sites order language and country both ways.
    """
    first = next(iter(_segments(address)), "")
    if first in _BARE_LANGUAGES:
        return frozenset({first})
    match = re.fullmatch(r"([a-z]{2})[-_]([a-z]{2}|hans|hant)", first)
    if not match:
        return frozenset()
    return frozenset(part for part in match.groups() if part in _LANGUAGES)


def other_language(address: str, website: str) -> bool:
    """Whether a page sits under another language's path than the company site.

    The readers are written for English, so English pages are always kept
    beside the site's own language, and a site at its root has English only.
    """
    page = languages(address)
    return bool(page) and not page & (languages(website) | {"en"})


def microsite_job_id(address: str) -> str | None:
    match = re.search(rf"/({_GUID})/job/?$", urlsplit(address).path, re.I)
    return match[1] if match else None


def page_type(address: str, label: str = "", *, job_sitemap: bool = False) -> str:
    parts = _segments(address)
    host_role = (urlsplit(address).hostname or "").split(".")[0]
    anchor = re.sub(r"[^a-z0-9]+", "-", label.casefold()).strip("-")
    if any(_ARCHIVE.search(part) for part in parts):
        return "archive"
    if job_sitemap:
        return "posting"
    if microsite_job_id(address):
        return "posting"
    job_sections = [index for index, part in enumerate(parts) if part in _JOBS]
    if job_sections:
        trailing = parts[job_sections[-1] + 1 :]
        if (
            trailing
            and ("job" in parts or "jobs" in parts or _VARIABLE.search(trailing[-1]))
            and trailing[0] not in {"search", "locations", "categories", "all"}
        ):
            return "posting"
        return "careers"
    if not parts:
        return {
            "careers": "careers",
            "jobs": "careers",
            "investors": "investors",
            "newsroom": "newsroom",
            "docs": "docs",
        }.get(host_role, "home")
    for index, part in enumerate(parts):
        if part in _NEWS or part.endswith(("-news-releases", "-press-releases")):
            return "release" if index + 1 < len(parts) else "newsroom"
    for kind, aliases in _SECTIONS.items():
        if aliases.intersection(parts):
            return kind
    if parts[-1].startswith("about-"):
        return "about"
    if host_role in {"careers", "jobs"} or anchor in _JOBS:
        return "careers"
    if anchor in _NEWS:
        return "newsroom"
    for kind, aliases in _SECTIONS.items():
        if anchor in aliases:
            return kind
    return "other"


def template(address: str, kind: str) -> str:
    origin = urlsplit(address).netloc
    parts = _segments(address)
    if kind == "archive":
        # Collapse changing meeting titles, committee names, dates and query values.
        return f"{origin}/<archive>"
    if kind == "posting":
        return f"{origin}/<posting>"
    if kind == "posting_data":
        return f"{origin}/<posting-data>"
    return origin + "/" + "/".join(_VARIABLE.sub("<id>", part) for part in parts)


def priority(address: str, kind: str, as_of: str) -> int:
    match = _YEAR.search(unquote(urlsplit(address).path))
    stale = False
    if match and len(as_of) >= 7:
        age = (int(as_of[:4]) - int(match[1])) * 12 + int(as_of[5:7]) - int(match[2] or 12)
        stale = age >= 18
    baseline = 76 if kind in _REQUIRED else 65 if kind in TARGETS else 46
    if kind == "archive":
        baseline = 15
    depth = len(_segments(address))
    return baseline - min(depth, 6) - (16 if stale else 0)


def scope(task: dict) -> tuple[str, str, str]:
    address = task["url"]
    kind = task.get("page_type") or page_type(address)
    return urlsplit(address).netloc, kind, template(address, kind)


def organic(task: dict) -> bool:
    return task["role"] in {
        "official",
        "filing",
        "news",
        "jobs",
        "technical",
        "sitemap_page",
        "linked_data",
    }


def rank(
    tasks: list[dict],
    pending: list[dict],
    budget: int,
    *,
    confirmed_job_hosts: frozenset[str] = frozenset(),
) -> list[dict]:
    hosts: Counter[str] = Counter()
    types: Counter[str] = Counter()
    templates: Counter[str] = Counter()
    empty_types: Counter[str] = Counter()
    empty_templates: Counter[str] = Counter()
    for task in tasks:
        attempts = task["attempts"]
        if not attempts:
            continue
        authority, kind, group = scope(task)
        if task["role"] not in {"sitemap", "offering"}:
            hosts[authority] += attempts
        if organic(task):
            types[kind] += attempts
            templates[group] += attempts
            empty = attempts - int(bool(task.get("novel_evidence")))
            empty_types[kind] += empty
            empty_templates[group] += empty
    cap = max(1, budget * 15 // 100)

    eligible = []
    for task in pending:
        priority = task["priority"]
        if not organic(task):
            eligible.append((-priority, task["url"], task))
            continue
        authority, kind, group = scope(task)
        if empty_types[kind] >= cap or empty_templates[group] >= cap:
            continue
        host_bonus = 14 if hosts[authority] < 2 and kind != "archive" else 0
        if types[kind] < TARGETS.get(kind, 0):
            priority += 12
        else:
            failures = empty_types[kind]
            priority -= min(failures * 3, 24) * failures // max(1, types[kind])
        if kind == "posting" and authority in confirmed_job_hosts:
            priority += 8
        failures = empty_templates[group]
        priority += host_bonus - min(failures * 4, 24) * failures // max(1, templates[group])
        eligible.append((-priority, task["url"], task))
    return [
        item[2]
        for item in sorted(eligible, key=lambda item: (item[2]["role"] != "seed", *item[:2]))
    ]
