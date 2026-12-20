from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from pheasant_gtm.evidence import passages, subject
from pheasant_gtm.sources import Document, same_site
from pheasant_gtm.tech_taxonomy import CONCEPTS, KINDS, members
from pheasant_gtm.technology import ALL, Scope

VERSION = 4
_TEXT_KINDS = ("official", "jobs", "filing", "news", "external")
_MAX_SOURCES = 5
_MAX_GENERIC = 3

_GENERIC: dict[str, tuple[str, tuple[str, ...]]] = {
    "ai": (
        r"artificial intelligence|AI[- ](?:models?|agents?|solutions?|platforms?|tools?|"
        r"capabilities|powered|driven|enabled|assistants?|use cases?)|generative AI",
        ("GenAI",),
    ),
    "machine-learning": (
        r"machine[- ]learning|deep learning|computer vision|natural language processing|"
        r"predictive (?:models?|modeling|analytics)|neural networks?",
        ("ML engineer", "ML models", "ML pipelines", "ML platform", "NLP"),
    ),
    "generative-ai": (
        r"generative AI|large language models?|retrieval[- ]augmented generation|AI agents?|"
        r"agentic (?:AI|workflows?|systems?)|LLM[- ](?:based|powered|applications?|models?|"
        r"agents?|apps?)",
        ("GenAI", "LLMs", "RAG"),
    ),
    "mlops": (r"model (?:deployment|monitoring|serving|registry)", ("MLOps",)),
    "data-analytics": (
        r"data (?:warehouse|warehousing|lake|lakehouse|pipelines?|engineering|platform|"
        r"analytics|governance|integration|visuali[sz]ation|modeling|mart)|"
        r"business intelligence|analytics (?:platform|tools?|stack)",
        ("ETL", "ELT", "BI tools", "BI platform", "BI reporting", "BI developer"),
    ),
    "databases-search": (
        r"relational databases?|database (?:administration|design|management|systems?|"
        r"development)|vector databases?",
        ("NoSQL", "DBA", "RDBMS"),
    ),
    "programming-languages": (
        r"programming languages?|scripting languages?|object[- ]oriented programming",
        (),
    ),
    "scientific-computing": (
        r"statistical (?:software|analysis|programming|modeling|methods)|scientific computing|"
        r"numerical (?:methods|analysis|modeling|simulation)|computational (?:modeling|"
        r"fluid dynamics|chemistry|biology)|finite element|design of experiments|"
        r"laboratory information management|electronic lab(?:oratory)? notebooks?",
        ("CFD", "FEA", "LIMS", "ELN"),
    ),
    "optimization": (
        r"mathematical optimi[sz]ation|operations research|linear programming|mixed[- ]integer|"
        r"constraint programming|optimi[sz]ation (?:models?|solvers?|algorithms?|engines?|"
        r"software)|metaheuristics?",
        ("MILP", "MIP"),
    ),
    "simulation": (
        r"discrete[- ]event simulation|simulation (?:models?|modeling|software|tools?|studies)|"
        r"digital twins?|Monte Carlo simulations?",
        (),
    ),
    "workflow-automation": (
        r"robotic process automation|workflow automation|business process automation",
        ("RPA",),
    ),
    "automation": (r"process automation (?:software|platform|tools?)", ()),
    "supply-chain": (
        r"supply chain (?:systems?|software|technology|platforms?|applications?|"
        r"planning (?:systems?|software|tools?))",
        (),
    ),
    "supply-chain-planning": (
        r"demand planning (?:systems?|software|tools?)|procurement (?:systems?|software|platform)|"
        r"source[- ]to[- ]pay|procure[- ]to[- ]pay",
        ("S&OP", "IBP", "MRP"),
    ),
    "supply-chain-design": (
        r"network design (?:software|tools?|models?)|route optimi[sz]ation|routing software",
        (),
    ),
    "enterprise-applications": (r"enterprise applications?|enterprise software", ()),
    "erp": (r"enterprise resource planning", ("ERP",)),
    "epm": (
        r"financial planning (?:software|systems?|tools?)|consolidation (?:software|systems?)|"
        r"enterprise performance management",
        ("EPM",),
    ),
    "crm": (r"customer relationship management", ("CRM",)),
    "hcm": (r"human capital management|payroll (?:systems?|software)", ("HRIS", "HCM")),
    "ats": (r"applicant tracking (?:systems?|software)", ()),
    "wms": (r"warehouse management (?:systems?|software|solutions?)", ("WMS",)),
    "wes": (r"warehouse execution (?:systems?|software)", ("WES",)),
    "wcs": (
        r"warehouse control (?:systems?|software)|automated storage and retrieval|"
        r"autonomous mobile robots?",
        ("WCS", "AS/RS", "ASRS", "AMR", "AMRs"),
    ),
    "tms": (r"transportation management (?:systems?|software)", ("TMS",)),
    "freight-visibility": (r"freight visibility|telematics", ("ELD", "ELDs")),
    "oms": (r"order management (?:systems?|software)", ("OMS",)),
    "mes": (r"manufacturing execution (?:systems?|software)", ("MES",)),
    "qms": (r"quality management (?:systems?|software)", ("QMS", "eQMS")),
    "scada": (
        r"distributed control systems?|industrial control systems?|programmable logic controllers?",
        ("SCADA", "PLC", "PLCs", "DCS", "HMI"),
    ),
    "plm": (r"product lifecycle management", ("PLM",)),
    "cad": (r"computer[- ]aided design", ("CAD", "CAD/CAM")),
    "ehr": (r"electronic (?:health|medical) records?", ("EHR", "EMR")),
    "financial-systems": (
        r"core banking|policy administration systems?|claims (?:systems?|platform)|"
        r"payment processing (?:systems?|platform)",
        (),
    ),
    "pos": (r"point[- ]of[- ]sale", ("POS",)),
    "construction": (r"construction management software|building information modeling", ("BIM",)),
    "eam": (
        r"enterprise asset management|computeri[sz]ed maintenance management",
        ("EAM", "CMMS"),
    ),
    "field-service": (r"field service management", ()),
    "cloud-infrastructure": (
        r"cloud (?:platforms?|infrastructure|computing|migration|services|architecture)|"
        r"hybrid cloud|multi[- ]cloud|infrastructure as code",
        ("IaaS", "PaaS"),
    ),
    "containers-delivery": (
        r"DevOps|continuous (?:integration|delivery|deployment)|containeri[sz]ation|"
        r"container orchestration",
        ("CI/CD",),
    ),
    "security-observability": (
        r"identity and access management|zero trust|observability|"
        r"endpoint (?:detection|security)",
        ("SIEM", "SOC 2"),
    ),
    "application-development": (
        r"web development|mobile (?:app )?development|full[- ]stack|microservices|"
        r"REST(?:ful)? APIs?",
        (),
    ),
}


def _compile(phrases: str, acronyms: tuple[str, ...]) -> re.Pattern:
    parts = [rf"(?i:(?<![\w-])(?:{phrases})(?![\w-]))"]
    if acronyms:
        spelled = "|".join(re.escape(term) for term in sorted(acronyms, key=len, reverse=True))
        parts.append(rf"(?<![\w-])(?:{spelled})(?![\w-])")
    return re.compile("|".join(parts))


_PATTERNS = {key: _compile(*value) for key, value in _GENERIC.items()}


def _source(doc: Document) -> dict:
    return {
        "url": doc.url,
        "kind": doc.kind,
        "content_sha256": doc.content_sha256,
        "published": doc.published,
    }


def _scanned(doc: Document, as_of: str) -> bool:
    if not doc.attributed or doc.quarantined or not doc.text:
        return False
    return not (doc.expires and doc.expires < as_of)


def coverage(
    documents: list[Document],
    candidates: list[dict],
    *,
    website: str | None,
    name: str | None,
    as_of: str,
    scope: Scope = ALL,
) -> dict:
    selected = {
        concept.id
        for concept in CONCEPTS
        if scope.names is None or not members(concept.id).isdisjoint(scope.names)
    }
    basis: Counter = Counter()
    markup_pages = 0
    generic: dict[str, list[dict]] = defaultdict(list)
    for doc in sorted(documents, key=lambda d: d.url):
        if not _scanned(doc, as_of):
            continue
        if doc.kind not in _TEXT_KINDS:
            continue
        basis[doc.kind] += 1
        first_party = bool(website) and same_site(doc.url, website)
        if doc.kind == "official" and first_party:
            markup_pages += 1
        third_party = doc.kind in {"news", "external"} and not first_party
        seen_here = set()
        for passage in passages(doc):
            if third_party and not subject(passage, name, allow_first_person=False):
                continue
            for concept, pattern in _PATTERNS.items():
                if (
                    concept not in selected
                    or concept in seen_here
                    or len(generic[concept]) >= _MAX_GENERIC
                ):
                    continue
                if match := pattern.search(passage):
                    seen_here.add(concept)
                    generic[concept].append({**_source(doc), "term": " ".join(match[0].split())})
    named: dict[str, dict[str, list[dict]]] = defaultdict(dict)
    for item in candidates:
        if item["field"] not in {"technology_stack", "web_technologies"}:
            continue
        value = item["value"]
        if not isinstance(value, str):
            continue
        cite = item["evidence"]
        source = {
            "url": cite["url"],
            "kind": cite.get("source"),
            "content_sha256": cite.get("content_sha256"),
            "published": cite.get("published"),
            "relation": cite.get("relation") or cite.get("context"),
        }
        if not scope.admits(value):
            continue
        for concept in CONCEPTS:
            if value in members(concept.id):
                sources = named[concept.id].setdefault(value, [])
                if len(sources) < _MAX_SOURCES and source not in sources:
                    sources.append(source)
    text_scanned = sum(basis.values())
    categories = []
    for concept in CONCEPTS:
        products = named.get(concept.id, {})
        mentions = generic.get(concept.id, [])
        searched = markup_pages if concept.id == "public-website" else text_scanned
        if concept.id not in selected:
            status = "not_selected"
        elif products:
            status = "named"
        elif mentions:
            status = "category_only"
        elif searched:
            status = "searched_not_found"
        else:
            status = "not_scanned"
        categories.append(
            {
                "id": concept.id,
                "label": concept.label,
                "kind": concept.kind,
                "broader": list(concept.broader),
                "status": status,
                "technologies": [
                    {"name": product, "sources": sources}
                    for product, sources in sorted(products.items())
                ],
                "mentions": mentions,
                "searched": searched,
            }
        )
    return {
        "version": VERSION,
        "selection": scope.digest,
        "basis": {
            **{kind: basis.get(kind, 0) for kind in _TEXT_KINDS},
            "website_markup": markup_pages,
            "hosts": len({urlsplit(doc.url).hostname for doc in documents if doc.attributed}),
        },
        "status_counts": dict(Counter(row["status"] for row in categories)),
        "status_counts_by_kind": {
            kind: dict(Counter(row["status"] for row in categories if row["kind"] == kind))
            for kind in KINDS
        },
        "categories": categories,
    }
