from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from pheasant_gtm.sources import host, same_site

PRIMARY, KNOWN, CREDIBLE, OTHER = "primary", "known", "credible", "other"

CITABLE = frozenset({PRIMARY, KNOWN, CREDIBLE})

SECONDARY = frozenset({CREDIBLE})

OPERATOR_ROLES = frozenset({"seed"})

VERIFIED_ACQUISITION = frozenset({"registry", "regulatory", "dns"})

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

PRESS_HOSTS = frozenset(
    {
        "reuters.com",
        "apnews.com",
        "afp.com",
        "businesswire.com",
        "prnewswire.com",
        "globenewswire.com",
        "newswire.ca",
        "marketscreener.com",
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
