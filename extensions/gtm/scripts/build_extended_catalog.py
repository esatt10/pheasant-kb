# ruff: noqa: E501
"""Build pheasant_gtm/technology_catalog_extended.json from O*NET 31.0 software skills.

Usage (from the repository root, after downloading O*NET 31.0's
software_skills.csv into ONET_DIR):

    python -I extensions/gtm/scripts/build_extended_catalog.py ONET_DIR CORE OUT

where CORE is extensions/gtm/src/pheasant_gtm/technology_catalog.json and OUT
is technology_catalog_extended.json beside it. Rebuild after changing the core
catalog: a name the core tier gains leaves the extended tier.

O*NET 31.0 is published by USDOL/ETA under CC BY 4.0
(https://www.onetcenter.org/database.html); the output carries the required
attribution and the list of changes.

O*NET lists ~8,750 software "workplace examples" across 133 categories. Some are
named products ("Autodesk Inventor"), some are generic descriptions ("Contract
tracking software"). This keeps named products, derives their spellings, maps
each O*NET category to a Pheasant family, and skips anything the curated core
catalog already names. Deterministic: the same inputs build the same file.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

FAMILY = {
    # Existing families.
    "Analytical or scientific software": "Scientific & statistical computing",
    "Eye tracking software": "Scientific & statistical computing",
    "Data base user interface and query software": "Data & analytics",
    "Data base reporting software": "Data & analytics",
    "Business intelligence and data analysis software": "Data & analytics",
    "Data mining software": "Data & analytics",
    "Data conversion software": "Data & analytics",
    "Metadata management software": "Data & analytics",
    "Charting software": "Data & analytics",
    "Data base management system software": "Databases & search",
    "Object oriented data base management software": "Databases & search",
    "Information retrieval or search software": "Databases & search",
    "Medical software": "Healthcare & clinical systems",
    "Computer aided design CAD software": "Engineering design (CAD)",
    "Computer aided manufacturing CAM software": "Engineering design (CAD)",
    "Computer aided design CAD and computer aided manufacturing CAM system": "Engineering design (CAD)",
    "Enterprise resource planning ERP software": "Enterprise resource planning (ERP)",
    "Human resources software": "HR & workforce systems",
    "Industrial control software": "Industrial automation & SCADA",
    "Manufacturing execution system MES software": "Manufacturing execution (MES)",
    "Materials requirements planning logistics and supply chain software": "Supply chain planning & procurement",
    "Inventory management software": "Supply chain planning & procurement",
    "Procurement software": "Supply chain planning & procurement",
    "Bar coding software": "Warehouse management (WMS)",
    "Mailing and shipping software": "Transportation & freight (TMS)",
    "Customer relationship management CRM software": "CRM & business operations",
    "Sales and marketing software": "CRM & business operations",
    "Helpdesk or call center software": "CRM & business operations",
    "Contact center software": "CRM & business operations",
    "Point of sale POS software": "Retail, commerce & POS",
    "Facilities management software": "Enterprise asset management (EAM)",
    "Development environment software": "Application development",
    "Object or component oriented development software": "Application development",
    "Web platform development software": "Application development",
    "Program testing software": "Application development",
    "Compiler and decompiler software": "Application development",
    "Graphical user interface development software": "Application development",
    "Requirements analysis and system architecture software": "Application development",
    "Application server software": "Application development",
    "File versioning software": "Containers & delivery",
    "Configuration management software": "Containers & delivery",
    "Expert system software": "AI & machine learning",
    "Voice recognition software": "AI & machine learning",
    "Voice synthesizer and recognition software": "AI & machine learning",
    "Text to speech conversion software": "AI & machine learning",
    "Transaction security and virus protection software": "Security & observability",
    "Network security or virtual private network VPN management software": "Security & observability",
    "Network security and virtual private network VPN equipment software": "Security & observability",
    "Authentication server software": "Security & observability",
    "Cloud-based protection or security software": "Security & observability",
    "Network monitoring software": "Security & observability",
    "Cloud-based management software": "Cloud & infrastructure",
    "Cloud-based data access and sharing software": "Cloud & infrastructure",
    "Software defined networking/ virtualization software": "Cloud & infrastructure",
    "Enterprise application integration software": "Integration platforms (iPaaS)",
    "Platform interconnectivity software": "Integration platforms (iPaaS)",
    "Gateway software": "Integration platforms (iPaaS)",
    "Financial analysis software": "Finance & planning (EPM)",
    "Risk management data and analysis software": "Finance & planning (EPM)",
    # New families.
    "Accounting software": "Accounting & finance software",
    "Tax preparation software": "Accounting & finance software",
    "Billing and invoicing software": "Accounting & finance software",
    "Audit software": "Accounting & finance software",
    "Time accounting software": "Accounting & finance software",
    "Word processing software": "Office & productivity",
    "Spreadsheet software": "Office & productivity",
    "Presentation software": "Office & productivity",
    "Office suite software": "Office & productivity",
    "Desktop publishing software": "Office & productivity",
    "Calendar and scheduling software": "Office & productivity",
    "Electronic mail software": "Office & productivity",
    "Spell checkers": "Office & productivity",
    "Dictionary software": "Office & productivity",
    "Fax software": "Office & productivity",
    "Label making software": "Office & productivity",
    "Internet browser software": "Office & productivity",
    "Foreign language software": "Office & productivity",
    "Desktop communications software": "Collaboration & communications",
    "Video conferencing software": "Collaboration & communications",
    "Network conferencing software": "Collaboration & communications",
    "Instant messaging software": "Collaboration & communications",
    "Mobile messaging service software": "Collaboration & communications",
    "Interactive voice response software": "Collaboration & communications",
    "Internet protocol IP multimedia subsystem software": "Collaboration & communications",
    "Communications server software": "Collaboration & communications",
    "Graphics or photo imaging software": "Design, media & publishing",
    "Video creation and editing software": "Design, media & publishing",
    "Music or sound editing software": "Design, media & publishing",
    "Computer imaging software": "Design, media & publishing",
    "Web page creation and editing software": "Design, media & publishing",
    "Pattern design software": "Design, media & publishing",
    "Action games": "Design, media & publishing",
    "Project management software": "Project & work management",
    "Process mapping and design software": "Project & work management",
    "Procedure management software": "Project & work management",
    "Content workflow software": "Project & work management",
    "Document management software": "Document & content management",
    "Library software": "Document & content management",
    "Categorization or classification software": "Document & content management",
    "Backup or archival software": "Document & content management",
    "Data compression software": "Document & content management",
    "Filesystem software": "Document & content management",
    "Optical character reader OCR or scanning software": "Document & content management",
    "Portal server software": "Document & content management",
    "Computer based training software": "Learning & education",
    "Multi-media educational software": "Learning & education",
    "Compliance software": "Legal & compliance",
    "Legal management software": "Legal & compliance",
    "License management software": "Legal & compliance",
    "Operating system software": "Networking & IT operations",
    "Network operating system enhancement software": "Networking & IT operations",
    "Network operation system software": "Networking & IT operations",
    "Switch or router software": "Networking & IT operations",
    "WAN switching software and firmware": "Networking & IT operations",
    "LAN software": "Networking & IT operations",
    "Wireless software": "Networking & IT operations",
    "Bridge software": "Networking & IT operations",
    "Network connectivity terminal emulation software": "Networking & IT operations",
    "Device drivers or system software": "Networking & IT operations",
    "Administration software": "Networking & IT operations",
    "Enterprise system management software": "Networking & IT operations",
    "Storage networking software": "Networking & IT operations",
    "Storage media loading software": "Networking & IT operations",
    "Clustering software": "Networking & IT operations",
    "Internet directory services software": "Networking & IT operations",
    "Transaction server software": "Networking & IT operations",
    "Access software": "Networking & IT operations",
    "Mobile operator specific application software": "Networking & IT operations",
    "Map creation software": "Geospatial & mapping",
    "Geographic information system": "Geospatial & mapping",
    "Mobile location based services software": "Geospatial & mapping",
    "Route navigation software": "Geospatial & mapping",
    "Flight control software": "Aviation systems",
    "Aviation ground support software": "Aviation systems",
}
# Vendor names O*NET puts before a product. "Autodesk Revit" is also written
# "Revit"; the vendor-less spelling is kept when it is not an ordinary word.
VENDORS = {
    "Microsoft",
    "Oracle",
    "SAP",
    "IBM",
    "Adobe",
    "Autodesk",
    "Intuit",
    "Google",
    "Amazon",
    "Apple",
    "Atlassian",
    "Salesforce",
    "Siemens",
    "Bentley",
    "Esri",
    "ESRI",
    "Cisco",
    "VMware",
    "Corel",
    "Sage",
    "Infor",
    "Epicor",
    "Trimble",
    "Hexagon",
    "AVEVA",
    "Emerson",
    "Rockwell",
    "Honeywell",
    "PTC",
    "Ansys",
    "ANSYS",
    "MathWorks",
    "Minitab",
    "Wolfram",
    "Apache",
    "Dassault",
    "Novell",
    "Symantec",
    "McAfee",
    "Citrix",
    "Avid",
    "Blackbaud",
    "Thomson",
    "Wolters",
    "Kluwer",
    "Cerner",
    "Epic",
    "Meditech",
    "Allscripts",
    "Bloomberg",
    "Moody's",
    "Workday",
    "ADP",
    "Kronos",
    "Quest",
    "Hyland",
    "OpenText",
    "Unify",
    "Ellucian",
    "Nuance",
    "Hewlett",
    "Packard",
    "HP",
    "Dell",
    "SolarWinds",
    "Splunk",
    "Tableau",
    "Qlik",
    "Teradata",
    "Informatica",
    "Systems",
    "Software",
    "Technologies",
    "Corporation",
    "Inc.",
    "The",
    "Solutions",
}
# Social networks are where a company markets, not what it runs: every page
# footer links them.
SOCIAL = {
    "Facebook",
    "Instagram",
    "LinkedIn",
    "Myspace",
    "MySpace",
    "Pinterest",
    "Reddit",
    "Snapchat",
    "TikTok",
    "Tumblr",
    "Twitter",
    "X",
    "YouTube",
    "Flickr",
    "WhatsApp",
    "Vimeo",
    "Yelp",
}
# Industry acronyms that name a kind of system, a standard or a measure, never one product.
TECH_ACRONYMS = {
    "SCADA",
    "RFID",
    "FMEA",
    "HVAC",
    "PLC",
    "CMMS",
    "EDI",
    "GPS",
    "GIS",
    "HTML",
    "XML",
    "JSON",
    "CNC",
    "BIM",
    "LIMS",
    "HRIS",
    "HRMS",
    "ICAP",
    "OASIS",
    "FMECA",
    "HAZOP",
    "PPAP",
    "APQP",
    "SPC",
    "MSDS",
    "OSHA",
    "HIPAA",
    "ICD",
    "CPT",
    "HL7",
    "DICOM",
    "PACS",
    "RIS",
    "EHR",
    "EMR",
    "ERP",
    "CRM",
    "MRP",
    "MES",
    "WMS",
    "TMS",
    "POS",
    "VPN",
    "LAN",
    "WAN",
    "SQL",
    "OLAP",
    "ETL",
    "SNMP",
    "VOIP",
    "IVR",
    "OCR",
    "CAD",
    "CAM",
    "CAE",
    "FEA",
    "CFD",
    "PDM",
    "PLM",
    "NAICS",
    "UNSPSC",
    "GAAP",
    "IFRS",
    "XBRL",
    "SWIFT",
    "NACHA",
    "IMDS",
    "ASTM",
    "ANSI",
    "IEEE",
    "NFPA",
    "NIST",
    "FIPS",
    "NERC",
    "FERC",
    "COBOL",
    "FORTRAN",
    "UNIX",
    "LINUX",
}
# One-word names that are a word for a kind of software or a subject, never one
# product, which the corpus word list is too small to know ("Stormwater
# software", "Debuggers"). A name ending in a suffix English uses for such
# words ("Algorithmic", "Diagramming", "Toxicology") is treated the same way.
GENERIC_ONE_WORD = {
    "Aquifer",
    "Barcode",
    "Collision",
    "Darwin",
    "Echo",
    "Enigma",
    "Gait",
    "Hatchery",
    "Jail",
    "Keystroke",
    "Medicaid",
    "Mutation",
    "Outboard",
    "Pedigree",
    "Penta",
    "Ping",
    "Plume",
    "Pulsar",
    "Raster",
    "Stormwater",
    "Telephony",
    "Telnet",
    "Tropics",
    "Viking",
    "Wiki",
    "Workcell",
    "Antivirus",
    "Biofeedback",
    "Chatbot",
    "Multitask",
    "Multichannel",
    "Annuities",
    "Avionics",
    "Abstraction",
    "Datalog",
    "Fractal",
    "Fourier",
    "Gaussian",
    "Extensible",
    "Encoded",
    "Softphone",
    "Spectrophotometer",
    "Stochastic",
    "Interstate",
    "Microarchitecture",
    "Macroscopic",
    "Mesoscale",
    "Debuggers",
    "Decompilers",
    "Emulators",
    "Profilers",
    "Honeypot",
    "Paintbrush",
    "Restructured",
    "Concurrency",
    "Disassembler",
    "Compounder",
    "Autopsy",
    "Painter",
    "Persuasion",
    "Sunrise",
    "Beehive",
    "Cyclone",
}
GENERIC_SUFFIX = re.compile(
    r"(?:ing|tion|sion|ics|ic|al|ive|ity|ology|logy|graphy|metry|ous|ed|ary|ency|ance|ence|"
    r"ment|ism|ness|ure|ies|ers)$"
)
CONNECTORS = {"of", "for", "and", "the", "de", "&", "to", "in", "on", "a"}
TAIL = re.compile(r"\s+(?:software|systems?|program|programs|tools?|suite)$")
ACRONYM = re.compile(r"^[A-Z][A-Z0-9&+\-]{1,}$")


def wordlist(path: Path) -> set[str]:
    """Ordinary lowercase English words, one per line (``ordinary_words.txt``).

    Derived once from O*NET's task statements and the lowercase prose of
    crawled company pages (URLs removed, two or more occurrences). A product
    name made only of such words ("Contract tracking") is a description.
    """
    return set(path.read_text(encoding="utf-8").split())


def proper(token: str) -> bool:
    return any(ch.isupper() or ch.isdigit() for ch in token)


def ordinary(token: str, words: set[str]) -> bool:
    parts = [part for part in re.split(r"[-/]", token.lower()) if part]

    def known(part: str) -> bool:
        # "reservation" is read as "reservations"; "docs" as "doc".
        return part in words or f"{part}s" in words or (part.endswith("s") and part[:-1] in words)

    return bool(parts) and all(known(part) for part in parts)


def derive(
    example: str, words: set[str], generic_acronyms: set[str]
) -> tuple[str, list[str]] | None:
    tokens = example.split()
    prefix: list[str] = []
    for i, token in enumerate(tokens):
        if proper(token):
            prefix.append(token)
        elif token in CONNECTORS and prefix and i + 1 < len(tokens) and proper(tokens[i + 1]):
            prefix.append(token)
        else:
            break
    aliases: list[str] = []
    last = tokens[-1]
    if (
        ACRONYM.match(last)
        and len(last) >= 5
        and last not in TECH_ACRONYMS
        and last not in generic_acronyms
        and len(tokens) > 1
        and not ordinary(last, words)
    ):
        aliases.append(last)  # "Mixed integer optimizer MINTO", "Substance Flow Analysis STAN"
    if not prefix:
        return (example, aliases) if aliases else None
    first, rest = prefix[0], prefix[1:]
    sentence_case = not any(proper(t) and not ACRONYM.match(t) and not t.isdigit() for t in rest)
    if ordinary(first, words) and sentence_case:
        # "Contract tracking software", "Two-dimensional 2D computer aided design CAD software".
        return (example, aliases) if aliases else None
    if len(prefix) == 1 and ACRONYM.match(first) and len(first) <= 4:
        return None  # "HVAC tools software", "KCD cabinet design software": too ambiguous
    name = " ".join(prefix)
    name = TAIL.sub("", name) or name
    if not (name[-1].isalnum() or name[-1] in "+#)"):
        return None  # "Safety, Health and Environment software": a clipped description
    if all(
        ordinary(t, words) or ACRONYM.match(t) or any(c.isdigit() for c in t) or t in CONNECTORS
        for t in name.split()
    ):
        return None  # "3D Printing", "Reservation", "GIS Pro": a kind of software, not one
    if name in GENERIC_ONE_WORD or (
        re.fullmatch(r"[A-Z][a-z]+", name) and GENERIC_SUFFIX.search(name)
    ):
        return None
    if name in VENDORS or name in SOCIAL:
        return None  # "Siemens software" says nothing about which product
    spellings = [name]
    if example != name:
        spellings.append(example)
    # "Autodesk Revit" -> "Revit"; "Microsoft Project" stays whole ("Project" is a word).
    vendor_free = prefix[:]
    while vendor_free and vendor_free[0] in VENDORS:
        vendor_free = vendor_free[1:]
    if vendor_free and len(vendor_free) < len(prefix):
        rest_name = TAIL.sub("", " ".join(vendor_free)) or " ".join(vendor_free)
        if len(rest_name) >= 4 and not ordinary(vendor_free[0], words):
            if not ACRONYM.match(rest_name) or (
                len(rest_name) >= 5 and rest_name not in TECH_ACRONYMS
            ):
                spellings.append(rest_name)
    spellings.extend(aliases)
    return name, list(dict.fromkeys(spellings))


def main() -> None:
    onet, core_path, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    words = wordlist(Path(__file__).with_name("ordinary_words.txt"))
    rows = list(csv.DictReader(open(onet / "software_skills.csv", encoding="utf-8")))
    category: dict[str, Counter] = defaultdict(Counter)
    hot = set()
    for row in rows:
        category[row["Workplace Example"]][row["Element Name"]] += 1
        if row["Hot Technology"] == "Y":
            hot.add(row["Workplace Example"])
    missing = {c for counts in category.values() for c in counts} - set(FAMILY)
    if missing:
        raise SystemExit(f"unmapped O*NET categories: {sorted(missing)}")
    # Acronyms O*NET uses for categories ("CAD", "CRM", "EMR") are not products.
    generic_acronyms = set(re.findall(r"\b[A-Z][A-Z0-9]{1,}\b", " ".join(FAMILY)))
    for example in category:
        tokens = example.split()
        if (
            tokens[0][:1].isupper()
            and ordinary(tokens[0], words)
            and not proper("".join(tokens[1:-1]).replace(tokens[-1], ""))
        ):
            generic_acronyms.update(t for t in tokens[1:] if ACRONYM.match(t))
    core = json.loads(core_path.read_bytes().decode("utf-8"))
    taken = {
        alias.casefold()
        for items in core["families"].values()
        for item in items
        for alias in item.split("|")
    }
    core_aliases = frozenset(taken)
    families: dict[str, list[str]] = defaultdict(list)
    kept_hot, dropped, collided = [], Counter(), 0
    for example in sorted(category):
        derived = derive(example, words, generic_acronyms)
        if derived is None:
            dropped["generic"] += 1
            continue
        name, spellings = derived
        if name.casefold() in taken:
            collided += 1
            continue
        # "Microsoft Power BI" is the core tier's "Power BI": any shared spelling
        # means one product, and the curated entry keeps it.
        tokens = name.split()
        while len(tokens) > 1 and tokens[0] in VENDORS:
            tokens = tokens[1:]
        if " ".join(tokens).casefold() in core_aliases or any(
            s.casefold() in core_aliases for s in spellings[1:] if not ACRONYM.match(s)
        ):
            collided += 1
            continue
        spellings = [
            s for s in spellings if s.casefold() not in taken and len(s) >= 3 and "|" not in s
        ]
        if not spellings or spellings[0] != name:
            collided += 1
            continue
        taken.update(s.casefold() for s in spellings)
        family = FAMILY[category[example].most_common(1)[0][0]]
        families[family].append("|".join(spellings))
        if example in hot:
            kept_hot.append(name)
    catalog = {
        "version": "1",
        "tier": "extended",
        "source": {
            "title": "O*NET 31.0 Database, Software Skills (software_skills.csv)",
            "publisher": "U.S. Department of Labor, Employment and Training Administration (USDOL/ETA)",
            "url": "https://www.onetcenter.org/database.html",
            "license": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "attribution": (
                "This catalog includes information from the O*NET 31.0 Database by the U.S. "
                "Department of Labor, Employment and Training Administration (USDOL/ETA). Used "
                "under the CC BY 4.0 license. O*NET® is a trademark of USDOL/ETA. Pheasant has "
                "modified all or some of this information. USDOL/ETA has not approved, endorsed, "
                "or tested these modifications."
            ),
            "changes": (
                "Kept named products and dropped generic descriptions; derived display names "
                "and spellings (vendor-free names, trailing product acronyms); mapped each O*NET "
                "category to a Pheasant technology family; omitted names the curated catalog "
                "already holds. Built by a deterministic script from the unmodified CSV."
            ),
        },
        "hot_technologies": sorted(kept_hot),
        "families": {family: sorted(items) for family, items in sorted(families.items())},
    }
    out.write_bytes((json.dumps(catalog, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    total = sum(len(items) for items in families.values())
    print(
        f"examples {len(category)} kept {total} generic {dropped['generic']} already-core {collided}"
    )
    for family, items in sorted(families.items(), key=lambda kv: -len(kv[1])):
        print(f"  {len(items):5} {family}")


if __name__ == "__main__":
    main()
