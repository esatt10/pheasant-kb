"""Offline lookup for the U.S. Census Bureau's 2022 NAICS structure."""

import re
from collections import Counter
from functools import cache
from importlib.resources import files
from os.path import commonprefix

EDITION = 2022
_RANGES = {
    "32": "31-33",
    "33": "31-33",
    "31": "31-33",
    "44": "44-45",
    "45": "44-45",
    "48": "48-49",
    "49": "48-49",
}


@cache
def titles() -> dict[str, str]:
    lines = (
        files("pheasant_gtm").joinpath("naics_2022.tsv").read_text(encoding="utf-8").splitlines()
    )
    return dict(line.split("\t", 1) for line in lines if line and not line.startswith("#"))


@cache
def descriptions() -> dict[str, str]:
    """The Census Bureau's 2022 definitions, opened and clipped
    (``scripts/build_naics_descriptions.py``); most industry groups have none."""

    lines = (
        files("pheasant_gtm")
        .joinpath("naics_2022_descriptions.tsv")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    return dict(line.split("	", 1) for line in lines if line and not line.startswith("#"))


def described(code: str) -> str:
    """``code``'s title and what it covers, for a judge choosing among siblings.

    Titles alone misled it: Basecamp's "web-based software" read as Computing
    Infrastructure Providers, whose definition excludes software publishing,
    while Software Publishers' says it publishes "through subscriptions". A
    code the Census leaves undefined is described by the codes beneath it."""

    title = titles()[code]
    if text := descriptions().get(code):
        return f"{title}. {text}"
    beneath = children(code)
    if len(beneath) == 1 and (text := descriptions().get(beneath[0][0])):
        return f"{title}. {text}"
    names = [name for _, name in beneath]
    return f"{title}. Includes: {'; '.join(names)}." if names else title


def classification(code: str, source: str) -> dict:
    labels = titles()
    sector = _RANGES.get(code[:2], code[:2])
    return {
        "edition": EDITION,
        "code": code,
        "sector_code": sector,
        "industry": labels[sector],
        "sub_industry": labels[code] if code != sector else None,
        "source": source,
    }


def children(code: str | None) -> list[tuple[str, str]]:
    """The codes one level below ``code`` in the 2022 structure, with titles.

    ``None`` is the root (the 20 sectors, ranges as one sector). A sector's
    children are its subsectors, a subsector's its industry groups, and an
    industry group's its six-digit national industries: the five-digit level
    is skipped, because a group's six-digit industries are what a reader acts
    on and a five-digit code is nearly always its only six-digit child's
    parent. A six-digit industry has none."""

    labels = titles()
    if not code:
        return [(key, title) for key, title in labels.items() if len(key) == 2 or "-" in key]
    if "-" in code:
        low, high = (int(part) for part in code.split("-"))
        heads = {str(number) for number in range(low, high + 1)}
        return [(key, title) for key, title in labels.items() if len(key) == 3 and key[:2] in heads]
    depth = {2: 3, 3: 4, 4: 6}.get(len(code))
    if depth is None:
        return []
    return [
        (key, title) for key, title in labels.items() if len(key) == depth and key.startswith(code)
    ]


def contains(ancestor: str, code: str) -> bool:
    """Whether ``code`` is ``ancestor`` or sits beneath it ("31-33" holds 333120)."""

    if "-" in ancestor:
        low, high = (int(part) for part in ancestor.split("-"))
        return code[:2].isdigit() and low <= int(code[:2]) <= high
    return code.startswith(ancestor)


def catalog() -> dict:
    return {"edition": EDITION, "codes": [classification(code, "reference") for code in titles()]}


_SUFFIXES = ("ing", "ers", "er", "es", "ed", "s", "e")


def _stem(word: str) -> str:
    """One word form for title matching: "manufacture", "manufacturing" and
    "manufacturers" are one term, as are "medicine" and "medicines"."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def _terms(text: str) -> set[str]:
    words = set(re.findall(r"[a-z]{3,}", text.casefold())) - {
        "and",
        "the",
        "for",
        "other",
        "all",
        "general",
        "miscellaneous",
        "company",
        "services",
    }
    return {_stem(word) for word in words}


@cache
def _indexed_titles() -> tuple[dict[str, set[str]], Counter]:
    groups = {
        code: _terms(label) for code, label in titles().items() if len(code) <= 4 or "-" in code
    }
    return groups, Counter(term for tokens in groups.values() for term in tokens)


def shortlist(evidence: str, limit: int = 6) -> list[tuple[str, str]]:
    """Retrieve valid broad codes from activity wording before any decision call."""
    query = _terms(evidence)
    groups, frequencies = _indexed_titles()
    matches = []
    for code, tokens in groups.items():
        shared = query & tokens
        if len(shared) >= 2:
            relevance = sum(1 / frequencies[term] for term in sorted(shared)) / len(tokens) ** 0.5
            matches.append((relevance, code))
    return [(code, titles()[code]) for _, code in sorted(matches, reverse=True)[:limit]]


def search_scope(evidence: str) -> str | None:
    """Use the common valid ancestor of activity matches for discovery."""
    codes = [code for code, _ in shortlist(evidence)]
    if not codes:
        return None
    if len(codes) == 1:
        return codes[0]
    sectors = {_RANGES.get(code[:2], code[:2]) for code in codes}
    if len(sectors) != 1:
        return None
    prefix = commonprefix(codes)
    return next(
        (prefix[:size] for size in range(len(prefix), 2, -1) if prefix[:size] in titles()),
        next(iter(sectors)),
    )


# What a company says it does, read as the NAICS industry it most likely
# sits in. Each rule names one 2022 code and the activity wording that points
# at it; the activity shortlist above contributes weakly beside them. Rules
# match the company's own descriptions (first-party pages, cited field
# evidence), so a customer industry named in a case study scores only when
# the company calls it its own business.
_ACTIVITY_RULES: tuple[tuple[str, str], ...] = (
    (
        "541512",
        r"(?:erp|crm|wms|tms|mes|software|system|systems|technology|cloud|platform|sap|oracle|"
        r"dynamics|salesforce|servicenow|workday|netsuite) (?:implementation|integration|"
        r"deployment|rollout|migration)s?|systems? integrat\w*|implementation partner|"
        r"(?:it|technology) (?:consulting|services|outsourcing)|managed (?:it )?services|"
        r"digital transformation|system selection",
    ),
    (
        "541511",
        r"custom software|software development (?:services|company|firm|agency)|"
        r"application development|app development (?:company|agency)",
    ),
    (
        "541611",
        r"management consult\w*|business consult\w*|strategy consult\w*|"
        r"(?:business|operational) transformation|process improvement|"
        r"organizational (?:change|design)|operating model|advisory (?:services|firm)",
    ),
    (
        "541614",
        r"supply chain (?:consult\w*|advisory|strategy|transformation)|logistics consult\w*|"
        r"(?:warehouse|distribution) (?:process|operations) (?:evaluation|design|consult\w*)|"
        r"supply chain (?:performance|optimization|planning) (?:analysis|services)",
    ),
    ("541613", r"marketing consult\w*|go-to-market consult\w*"),
    ("541618", r"(?:telecommunications|utilities|energy) consult\w*"),
    ("541690", r"(?:environmental|safety|regulatory|scientific|technical) consult\w*"),
    (
        "541330",
        r"engineering (?:services|firm|design)|(?:civil|structural|mechanical|electrical) "
        r"engineering",
    ),
    (
        "541211",
        r"(?:certified public )?accounting firm|audit(?:ing)? (?:and|&) (?:tax|assurance)|"
        r"tax (?:preparation|advisory) services",
    ),
    ("541110", r"law firm|legal services|attorneys? at law"),
    ("541810", r"advertising agency|creative agency|marketing agency|digital agency"),
    ("541715", r"research and development (?:company|firm|services)|contract research"),
    (
        "513210",
        r"\bsaas\b|software as a service|software (?:company|publisher|platform)|"
        r"subscription software|our (?:software|platform) (?:helps|enables|lets)",
    ),
    (
        "518210",
        r"(?:data center|colocation|web hosting|cloud hosting|cloud infrastructure) "
        r"(?:services|provider)|hosting provider",
    ),
    ("561311", r"(?:staffing|recruiting|recruitment|talent acquisition) (?:agency|firm|services)"),
    ("484121", r"(?:truckload|trucking|freight hauling|long-haul) (?:carrier|company|services)"),
    (
        "488510",
        r"freight (?:brokerage|forwarding)|third[- ]party logistics|\b3pl\b|"
        r"logistics (?:provider|services company)",
    ),
    ("493110", r"warehousing (?:and|&) (?:storage|distribution) services|public warehouse"),
    (
        "221122",
        r"electric (?:utility|cooperative|distribution company)|"
        r"distribution system operator|electric (?:service|power) to",
    ),
    (
        # Operating or controlling transmission is 221121's own definition:
        # grid operators (ISOs, RTOs, TSOs) are classified here, not as
        # distribution utilities.
        "221121",
        r"electric (?:transmission|grid) (?:company|owner)|bulk power system|"
        r"transmission system operator|independent system operator|"
        r"regional transmission organi[sz]ation|(?:power|electric) grid operator",
    ),
    (
        "522110",
        r"\b(?:commercial|community|retail|regional|national) bank\b|member fdic|"
        r"banking (?:services|company)|bank holding company",
    ),
    ("524126", r"(?:property|casualty) insurance (?:company|carrier|provider)|insurance carrier"),
    ("524210", r"insurance (?:agency|brokerage|broker)"),
    (
        "523940",
        r"(?:wealth|investment|asset) management (?:firm|company|services)|"
        r"financial advis\w+ (?:firm|services)",
    ),
    ("622110", r"\bhospital\b|medical center|health system"),
    ("621111", r"(?:physician|medical|primary care) (?:practice|group|clinic)"),
    ("611310", r"\buniversity\b|\bcollege\b"),
    (
        "611699",
        r"educational (?:organi[sz]ation|non-?profit|platform)|"
        r"online (?:learning|education) (?:platform|provider|company)",
    ),
    ("611430", r"(?:professional|corporate|management) training (?:company|provider|services)"),
    ("531210", r"real estate (?:brokerage|agency|agents?)|commercial real estate services"),
    ("236220", r"(?:commercial|general) contractor|construction management|design-build"),
    ("237990", r"engineering,? procurement,? (?:and )?construction|\bepc (?:contractor|company)"),
    ("238210", r"electrical contractor"),
    ("211120", r"oil and (?:natural )?gas (?:exploration|production)|upstream (?:oil|energy)"),
    ("325412", r"pharmaceutical (?:company|manufacturer|manufacturing)|drug (?:developer|maker)"),
    ("325199", r"chemical (?:company|manufacturer|manufacturing|producer)"),
    (
        "517111",
        r"(?:telecommunications|telecom|broadband|internet service) (?:provider|carrier|"
        r"company)|fiber network",
    ),
    ("517112", r"wireless (?:carrier|provider|network operator)"),
    (
        "423430",
        r"(?:technology|it|computer) (?:reseller|distributor|value-added reseller)|"
        r"\bvar\b",
    ),
    ("424210", r"pharmaceutical (?:wholesaler|distributor)"),
    ("445110", r"grocery (?:store|chain|retailer)|supermarkets?"),
    (
        "458110",
        r"(?:clothing|apparel) (?:retailer|store)s?|"
        r"retailer of (?:[a-z-]+ ){0,3}(?:clothing|apparel)",
    ),
    ("722511", r"\brestaurants?\b|dining"),
    ("481111", r"\bairlines?\b|air carrier"),
    ("336411", r"aircraft manufactur\w*|aerospace manufactur\w*"),
    ("332710", r"machine shop|precision machining|cnc machining"),
    ("813319", r"nonprofit (?:organization|association)|advocacy organization"),
    ("813910", r"(?:trade|industry|professional|business) association"),
    ("921190", r"(?:state|county|city|municipal|federal) (?:agency|government|department)"),
)


@cache
def _compiled_rules() -> tuple[tuple[str, re.Pattern], ...]:
    rules = tuple(
        (code, re.compile(rf"\b(?:{pattern})", re.I)) for code, pattern in _ACTIVITY_RULES
    )
    unknown = [code for code, _ in rules if code not in titles()]
    if unknown:
        raise ValueError(f"activity rules name codes outside NAICS {EDITION}: {unknown}")
    return rules


def _sector(code: str) -> str:
    return _RANGES.get(code[:2], code[:2])


def _band(value: float) -> str:
    return "high" if value >= 0.8 else "medium" if value >= 0.55 else "low"


def infer(passages: list[tuple[str, str]]) -> dict | None:
    """The most likely NAICS sector, group and industry for what a company says
    it does, with a confidence at each level and the phrases behind it.

    ``passages`` are ``(text, source url)``. Sector and industry are always
    answered when any activity wording matched; the confidence says how far
    to trust them. A rule match counts once per passage, the activity
    shortlist a quarter as much, and confidence scales with both the share of
    the score a level holds and how much evidence there was: one phrase is
    never more than a medium-confidence sector.
    """

    scores: Counter = Counter()
    basis: dict[str, dict] = {}
    for text, source in passages:
        for code, pattern in _compiled_rules():
            matches = {match[0].casefold() for match in pattern.finditer(text)}
            if not matches:
                continue
            scores[code] += 1
            entry = basis.setdefault(code, {"phrases": set(), "urls": set()})
            entry["phrases"].update(matches)
            if source:
                entry["urls"].add(source)
    joined = " ".join(text for text, _ in passages)
    for rank, (code, _) in enumerate(shortlist(joined, limit=4)):
        scores[code] += 0.25 / (rank + 1)
    if not scores:
        return None
    total = sum(scores.values())
    sectors: Counter = Counter()
    groups: Counter = Counter()
    for code, score in scores.items():
        sectors[_sector(code)] += score
        if len(code) >= 4:
            groups[code[:4]] += score
    sector, sector_score = sectors.most_common(1)[0]
    volume = min(1.0, total / 4)
    sector_confidence = round(min(0.9, sector_score / total * (0.5 + 0.45 * volume)), 2)
    in_sector = {code: score for code, score in scores.items() if _sector(code) == sector}
    group_scores = {group: score for group, score in groups.items() if _sector(group) == sector}
    code = sector
    group_confidence = industry_confidence = sector_confidence
    if group_scores:
        group, group_score = max(group_scores.items(), key=lambda item: (item[1], item[0]))
        group_confidence = round(sector_confidence * group_score / sector_score, 2)
        code = group if group in titles() else sector
        members = {key: value for key, value in in_sector.items() if key.startswith(group)}
        best, best_score = max(members.items(), key=lambda item: (item[1], len(item[0])))
        industry_confidence = round(group_confidence * best_score / group_score, 2)
        if len(best) == 6 and best_score / group_score >= 0.6:
            code = best
        else:
            industry_confidence = group_confidence
    result = classification(code, "inferred")
    result.update(
        industry_group=titles().get(code[:4]) if len(code) >= 4 else None,
        confidence={
            "sector": sector_confidence,
            "industry_group": group_confidence,
            "industry": industry_confidence,
        },
        confidence_label=_band(sector_confidence),
        method="activity_rules",
        basis=[
            {
                "code": key,
                "title": titles()[key],
                "phrases": sorted(basis[key]["phrases"])[:6],
                "evidence_urls": sorted(basis[key]["urls"])[:6],
            }
            for key, _ in scores.most_common()
            if key in basis
        ][:5],
        alternatives=[
            {"code": key, "title": titles()[key], "share": round(score / total, 2)}
            for key, score in scores.most_common(6)
            if key != code and score / total >= 0.05
        ][:5],
    )
    return result
