"""How far a page about a company can be trusted, read off where it came from.

A company is described from its own site first. A page on another site is
cited only when it is *known* (a registry or reference that identifies
companies, a page the operator supplied, or a profile the company's own site
names as itself) or *credible* (a government, education or intergovernmental
host, or an established news, business or trade publication or press wire).
Anything else a web search returns stays a lead: it can point the crawl at
the company's site, but it is never attributed, indexed or cited.

The standing of a page is also what orders the answers: the native
description asks first from the company's own pages and the known ones, and
reads the credible secondary pages only when that falls short
(``native_description.describe``).

Deterministic and model-free: a host list and a few suffix rules, no fetch.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from pheasant_gtm.sources import host, same_site

PRIMARY, KNOWN, CREDIBLE, OTHER = "primary", "known", "credible", "other"

#: Standings whose pages may be attributed and cited.
CITABLE = frozenset({PRIMARY, KNOWN, CREDIBLE})

#: Read only when the company's own and known pages fall short.
SECONDARY = frozenset({CREDIBLE})

#: Roles whose page the operator named: a seed URL or an input web collection.
OPERATOR_ROLES = frozenset({"seed"})

#: Acquisition paths that already verified what they read.
VERIFIED_ACQUISITION = frozenset({"registry", "regulatory", "dns"})

#: Registries and references that identify companies.
KNOWN_HOSTS = frozenset(
    {
        "wikipedia.org",
        "wikidata.org",
        "sec.gov",
        "gleif.org",
        "opencorporates.com",
        "company-information.service.gov.uk",
        "find-and-update.company-information.service.gov.uk",
        "companieshouse.gov.uk",
        "sedarplus.ca",
        "edgar-online.com",
    }
)

#: Established news, business and technology press, and press wires.
PRESS_HOSTS = frozenset(
    {
        # Wires and agencies.
        "reuters.com",
        "apnews.com",
        "afp.com",
        "businesswire.com",
        "prnewswire.com",
        "globenewswire.com",
        "newswire.ca",
        "marketscreener.com",
        # Business and financial press.
        "bloomberg.com",
        "wsj.com",
        "ft.com",
        "economist.com",
        "cnbc.com",
        "marketwatch.com",
        "barrons.com",
        "forbes.com",
        "fortune.com",
        "businessinsider.com",
        "fastcompany.com",
        "inc.com",
        "bizjournals.com",
        "axios.com",
        "theinformation.com",
        "nikkei.com",
        "handelsblatt.com",
        "lesechos.fr",
        "afr.com",
        "theglobeandmail.com",
        "financialpost.com",
        "economictimes.indiatimes.com",
        "livemint.com",
        "scmp.com",
        "investing.com",
        "finance.yahoo.com",
        "morningstar.com",
        "spglobal.com",
        "moodys.com",
        "fitchratings.com",
        # General news.
        "nytimes.com",
        "washingtonpost.com",
        "latimes.com",
        "usatoday.com",
        "theguardian.com",
        "bbc.com",
        "bbc.co.uk",
        "cnn.com",
        "npr.org",
        "abcnews.go.com",
        "cbsnews.com",
        "nbcnews.com",
        "aljazeera.com",
        "dw.com",
        "lemonde.fr",
        "spiegel.de",
        "elpais.com",
        "independent.co.uk",
        "telegraph.co.uk",
        "thetimes.co.uk",
        "smh.com.au",
        "abc.net.au",
        "cbc.ca",
        # Technology and trade press.
        "techcrunch.com",
        "theverge.com",
        "wired.com",
        "arstechnica.com",
        "venturebeat.com",
        "zdnet.com",
        "cnet.com",
        "computerworld.com",
        "infoworld.com",
        "cio.com",
        "networkworld.com",
        "siliconangle.com",
        "geekwire.com",
        "theregister.com",
        "techtarget.com",
        "fiercebiotech.com",
        "fiercepharma.com",
        "fiercehealthcare.com",
        "statnews.com",
        "modernhealthcare.com",
        "healthcaredive.com",
        "supplychaindive.com",
        "retaildive.com",
        "utilitydive.com",
        "constructiondive.com",
        "bankingdive.com",
        "americanbanker.com",
        "insurancejournal.com",
        "automotivenews.com",
        "aviationweek.com",
        "freightwaves.com",
        "manufacturing.net",
        "industryweek.com",
        "chemistryworld.com",
        "nature.com",
        "science.org",
    }
)

# Government and intergovernmental hosts: a ``.gov``/``.mil`` name, a national
# government second level (``gov.uk``, ``gouv.fr``, ``gc.ca``, ``go.jp``...),
# the EU's and the UN system's. Education: ``.edu`` and the national ``ac.``/
# ``edu.`` second levels.
_PUBLIC = re.compile(
    r"(?:^|\.)(?:gov|mil|edu|int)(?:\.[a-z]{2})?$"
    r"|(?:^|\.)(?:gouv|gob|govt|go|ac|gc|bund|gv|admin)\.[a-z]{2}$"
    r"|(?:^|\.)(?:europa\.eu|un\.org|oecd\.org|worldbank\.org|imf\.org|who\.int)$"
)


def standing(
    address: str,
    website: str,
    *,
    role: str = "",
    acquisition: str | None = None,
    profiles: Iterable[str] = (),
) -> str:
    """``primary``, ``known``, ``credible`` or ``other`` for one page."""

    if website and same_site(address, website):
        return PRIMARY
    if role in OPERATOR_ROLES or (acquisition or "") in VERIFIED_ACQUISITION:
        return KNOWN
    name = host(address).lower()
    if not name:
        return OTHER
    if _within(name, KNOWN_HOSTS) or _profile(address, profiles):
        return KNOWN
    if _within(name, PRESS_HOSTS) or _PUBLIC.search(name):
        return CREDIBLE
    return OTHER


def profiles(official: Iterable[dict]) -> list[str]:
    """The profile links (schema.org ``sameAs``) the company's own site names
    as its organization: a page under one of them is a known company link."""

    found: list[str] = []
    for node in official:
        same = node.get("sameAs")
        for value in [same] if isinstance(same, str) else same or ():
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                found.append(value)
    return list(dict.fromkeys(found))[:32]


def _within(name: str, hosts: frozenset[str]) -> bool:
    parts = name.split(".")
    return any(".".join(parts[index:]) in hosts for index in range(len(parts) - 1))


def _profile(address: str, links: Iterable[str]) -> bool:
    page = urlsplit(address)
    page_host, page_path = host(address).lower(), page.path.rstrip("/").lower()
    for link in links:
        parts = urlsplit(link)
        path = parts.path.rstrip("/").lower()
        if (
            host(link).lower() == page_host
            and path
            and (page_path == path or page_path.startswith(path + "/"))
        ):
            return True
    return False
