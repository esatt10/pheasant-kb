"""Versioned technology concepts, with a W3C SKOS representation."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

from pheasant_gtm.technology import TECHNOLOGY_CATEGORY, WEB_TECHNOLOGY

SCHEME = "urn:pheasant:gtm:technology"
VERSION = 4


@dataclass(frozen=True)
class Concept:
    id: str
    label: str
    broader: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    # "product": systems a company runs. "practice": methods and architectures
    # (data mesh, gradient boosting, RAG, LLM evaluation) that say how mature its
    # data, software and AI work is. A practice is never a product of the
    # category it relates to, so it is related rather than narrower.
    kind: str = "product"
    related: tuple[str, ...] = ()


CONCEPTS = (
    Concept("ai", "AI & machine learning", aliases=("AI", "AI/ML", "artificial intelligence")),
    Concept(
        "machine-learning", "Machine learning", ("ai",), ("ML", "ML frameworks", "machine learning")
    ),
    Concept("generative-ai", "Generative AI", ("ai",), ("GenAI", "LLM", "large language models")),
    Concept("mlops", "Machine learning operations", ("ai",), ("MLOps", "model operations")),
    Concept(
        "optimization",
        "Optimization & operations research",
        aliases=("optimization", "optimisation", "operations research", "constraint programming"),
    ),
    Concept(
        "simulation",
        "Simulation & digital twins",
        ("optimization",),
        ("simulation", "digital twin", "discrete-event simulation"),
    ),
    Concept(
        "scientific-computing",
        "Scientific & statistical computing",
        aliases=("scientific", "scientific computing", "statistics", "statistical software"),
    ),
    Concept(
        "programming-languages",
        "Programming languages",
        aliases=("coding languages", "languages", "programming"),
    ),
    Concept("automation", "Automation", aliases=("process automation",)),
    Concept(
        "workflow-automation",
        "Business process & workflow automation",
        ("automation",),
        ("RPA", "robotic process automation", "workflow automation", "business process automation"),
    ),
    Concept("supply-chain", "Supply chain & logistics", aliases=("supply chain", "logistics")),
    Concept("enterprise-applications", "Enterprise applications", aliases=("enterprise software",)),
    Concept("manufacturing-engineering", "Manufacturing & engineering systems"),
    Concept("cloud-infrastructure", "Cloud & infrastructure"),
    Concept("containers-delivery", "Containers & delivery", aliases=("CI/CD", "DevOps")),
    Concept(
        "data-analytics",
        "Data & analytics",
        aliases=("data", "analytics", "business intelligence", "BI", "data engineering"),
    ),
    Concept("databases-search", "Databases & search", aliases=("database", "databases")),
    Concept("crm", "CRM & business operations", ("enterprise-applications",)),
    Concept("erp", "Enterprise resource planning (ERP)", ("enterprise-applications",), ("ERP",)),
    Concept("hcm", "HR & workforce systems", ("enterprise-applications",)),
    Concept(
        "ats",
        "Recruiting & applicant tracking (ATS)",
        ("hcm",),
        ("applicant tracking", "recruiting software"),
    ),
    Concept(
        "epm",
        "Finance & planning (EPM)",
        ("enterprise-applications",),
        ("EPM", "CPM", "financial planning", "FP&A"),
    ),
    Concept("wms", "Warehouse management (WMS)", ("supply-chain",), ("WMS",)),
    Concept("wes", "Warehouse execution (WES)", ("supply-chain", "automation")),
    Concept("wcs", "Warehouse controls & automation", ("supply-chain", "automation")),
    Concept("tms", "Transportation & freight (TMS)", ("supply-chain",)),
    Concept("freight-visibility", "Freight visibility & forwarding", ("supply-chain",)),
    Concept("supply-chain-planning", "Supply chain planning & procurement", ("supply-chain",)),
    Concept(
        "supply-chain-design",
        "Supply chain design & route optimization",
        ("supply-chain", "optimization"),
        ("network design", "route optimization", "routing"),
    ),
    Concept("oms", "Order management (OMS)", ("supply-chain", "enterprise-applications")),
    Concept("mes", "Manufacturing execution (MES)", ("manufacturing-engineering",)),
    Concept("qms", "Quality management (QMS)", ("manufacturing-engineering",)),
    Concept("scada", "Industrial automation & SCADA", ("manufacturing-engineering", "automation")),
    Concept("plm", "Product lifecycle management (PLM)", ("manufacturing-engineering",)),
    Concept("cad", "Engineering design (CAD)", ("manufacturing-engineering",)),
    Concept("ehr", "Healthcare & clinical systems"),
    Concept("financial-systems", "Banking, payments & insurance systems"),
    Concept("pos", "Retail, commerce & POS"),
    Concept("construction", "Construction & project delivery"),
    Concept("eam", "Enterprise asset management (EAM)", ("enterprise-applications",)),
    Concept("field-service", "Field service management", ("enterprise-applications",)),
    Concept("security-observability", "Security & observability"),
    Concept("application-development", "Application development"),
    Concept(
        "integration-platforms",
        "Integration platforms (iPaaS)",
        ("enterprise-applications",),
        ("iPaaS", "integration platform", "middleware", "B2B integration", "EDI platform"),
    ),
    Concept(
        "office-productivity",
        "Office & productivity",
        aliases=("office software", "productivity software", "office suite"),
    ),
    Concept(
        "collaboration",
        "Collaboration & communications",
        aliases=("collaboration tools", "unified communications", "video conferencing"),
    ),
    Concept(
        "design-media",
        "Design, media & publishing",
        aliases=("creative software", "graphic design software", "desktop publishing"),
    ),
    Concept(
        "project-management",
        "Project & work management",
        aliases=("project management software", "work management", "PPM"),
    ),
    Concept(
        "content-management",
        "Document & content management",
        aliases=("document management", "ECM", "enterprise content management"),
    ),
    Concept(
        "accounting",
        "Accounting & finance software",
        ("enterprise-applications",),
        ("accounting software", "tax software", "billing software"),
    ),
    Concept(
        "learning",
        "Learning & education",
        aliases=("LMS", "learning management", "e-learning"),
    ),
    Concept(
        "legal-compliance",
        "Legal & compliance",
        aliases=("GRC", "legal software", "compliance software"),
    ),
    Concept(
        "it-operations",
        "Networking & IT operations",
        aliases=("IT operations", "networking", "operating systems", "ITOM"),
    ),
    Concept(
        "geospatial",
        "Geospatial & mapping",
        aliases=("GIS", "mapping software", "geospatial"),
    ),
    Concept(
        "aviation-systems", "Aviation systems", aliases=("flight software", "avionics software")
    ),
    Concept("public-website", "Public website", aliases=("web technologies", "web", "website")),
    Concept(
        "ai-models",
        "AI models & model providers",
        ("generative-ai",),
        ("foundation models", "LLM providers", "model providers", "AI models"),
    ),
    Concept(
        "llm-tooling",
        "AI agent frameworks & LLM tooling",
        ("generative-ai",),
        ("agent frameworks", "LLM frameworks", "agent SDKs", "LLM tooling"),
    ),
    Concept(
        "ai-evaluation-tools",
        "AI evaluation, observability & guardrail tools",
        ("generative-ai", "mlops"),
        ("LLM observability tools", "eval tools", "guardrail tools", "LLMOps tools"),
    ),
    Concept(
        "data-architecture",
        "Data architecture & management practices",
        aliases=(
            "data architecture",
            "data management",
            "data governance",
            "master data management",
            "data engineering practices",
        ),
        kind="practice",
        related=("data-analytics", "databases-search"),
    ),
    Concept(
        "software-architecture",
        "Software architecture & engineering practices",
        aliases=("software architecture", "software engineering", "engineering practices"),
        kind="practice",
        related=("application-development", "containers-delivery", "cloud-infrastructure"),
    ),
    Concept(
        "ml-methods",
        "Statistical & machine learning methods",
        aliases=("data science", "data science methods", "statistical methods", "ML techniques"),
        kind="practice",
        related=("machine-learning", "scientific-computing"),
    ),
    Concept(
        "optimization-methods",
        "Optimization methods",
        aliases=("operations research methods", "mathematical programming"),
        kind="practice",
        related=("optimization", "supply-chain-design"),
    ),
    Concept(
        "genai-techniques",
        "Generative AI techniques & agent patterns",
        aliases=("GenAI techniques", "agent patterns", "agent design patterns", "LLM techniques"),
        kind="practice",
        related=("generative-ai", "llm-tooling"),
    ),
    Concept(
        "ai-evaluation",
        "AI evaluation, safety & governance practices",
        aliases=("AI evaluation", "LLM evaluation", "evals", "AI governance", "responsible AI"),
        kind="practice",
        related=("ai", "ai-evaluation-tools"),
    ),
    Concept(
        "mlops-practices",
        "ML & LLM operations practices",
        aliases=("MLOps practices", "LLMOps"),
        kind="practice",
        related=("mlops",),
    ),
)
KINDS = ("product", "practice")

_BY_LABEL = {concept.label: concept.id for concept in CONCEPTS}
_TERMS = {
    term.casefold(): concept.id
    for concept in CONCEPTS
    for term in (concept.id, concept.label, *concept.aliases)
}
_AI_SUBSETS = {
    "machine-learning": (
        "PyTorch",
        "TensorFlow",
        "JAX",
        "scikit-learn",
        "XGBoost",
        "LightGBM",
        "CatBoost",
        "ONNX Runtime",
        "Hugging Face Transformers",
        "Keras",
        "OpenCV",
        "spaCy",
        "NLTK",
        "Hugging Face",
        "H2O.ai",
        "DataRobot",
        "Azure Machine Learning",
        "Databricks Mosaic AI",
        "Ultralytics YOLO",
        "Roboflow",
        "Label Studio",
        "NVIDIA DeepStream",
        "Amazon Rekognition",
        "Amazon Textract",
        "Google Document AI",
        "Azure AI Document Intelligence",
    ),
    "generative-ai": (
        "OpenAI",
        "Azure OpenAI",
        "Microsoft Foundry",
        "Amazon Bedrock",
        "Vertex AI",
        "Anthropic Claude",
        "Hugging Face Transformers",
        "vLLM",
        "LangChain",
        "LlamaIndex",
        "Model Context Protocol",
        "NVIDIA NeMo",
        "Hugging Face Diffusers",
        "Ollama",
        "Google Gemini",
        "Microsoft 365 Copilot",
        "GitHub Copilot",
        "ChatGPT Enterprise",
        "LangGraph",
        "CrewAI",
        "Microsoft AutoGen",
        "Semantic Kernel",
        "Meta Llama",
        "Mistral AI",
        "IBM watsonx",
        "Azure AI Search",
    ),
    "mlops": (
        "KubeFlow",
        "MLflow",
        "Weights & Biases",
        "NVIDIA Triton",
        "Ray Serve",
        "TensorRT",
        "Amazon SageMaker",
        "ONNX Runtime",
        "KServe",
        "Vertex AI",
        "Azure Machine Learning",
        "Databricks Mosaic AI",
        "DataRobot",
    ),
}


def concept_id(category: str) -> str:
    return _BY_LABEL[category]


def canonical_category(value: str) -> str | None:
    return _TERMS.get(value.strip().casefold())


@cache
def _members(category: str) -> frozenset[str]:
    names = {name for name, label in TECHNOLOGY_CATEGORY.items() if _BY_LABEL[label] == category}
    names.update(_AI_SUBSETS.get(category, ()))
    if category == "public-website":
        names.update(WEB_TECHNOLOGY)
    for concept in CONCEPTS:
        if category in concept.broader:
            names.update(_members(concept.id))
    return frozenset(names)


def members(category: str) -> frozenset[str]:
    """Every catalogued technology in ``category`` or a narrower concept."""
    return _members(category)


def category_products(category: str) -> list[str]:
    return sorted(_members(category))


def technology_labels(names: set[str]) -> list[str]:
    return [concept.label for concept in CONCEPTS if names.intersection(_members(concept.id))]


def taxonomy(*, skos: bool = False) -> dict:
    if not skos:
        return {
            "id": SCHEME,
            "version": VERSION,
            "concepts": [
                {
                    "id": concept.id,
                    "label": concept.label,
                    "broader": list(concept.broader),
                    "aliases": list(concept.aliases),
                    "kind": concept.kind,
                    "related": list(concept.related),
                    "product_count": len(_members(concept.id)),
                }
                for concept in CONCEPTS
            ],
        }
    return {
        "@context": {
            "skos": "http://www.w3.org/2004/02/skos/core#",
            "owl": "http://www.w3.org/2002/07/owl#",
            "dc": "http://purl.org/dc/terms/",
        },
        "@graph": [
            {
                "@id": SCHEME,
                "@type": "skos:ConceptScheme",
                "skos:prefLabel": {"@value": "Pheasant GTM technology", "@language": "en"},
                "owl:versionInfo": str(VERSION),
                "skos:hasTopConcept": [
                    {"@id": f"{SCHEME}:{concept.id}"} for concept in CONCEPTS if not concept.broader
                ],
            },
            *[
                {
                    "@id": f"{SCHEME}:{concept.id}",
                    "@type": "skos:Concept",
                    "skos:notation": concept.id,
                    "skos:prefLabel": {"@value": concept.label, "@language": "en"},
                    "skos:altLabel": [
                        {"@value": alias, "@language": "en"} for alias in concept.aliases
                    ],
                    "skos:inScheme": {"@id": SCHEME},
                    "skos:broader": [{"@id": f"{SCHEME}:{parent}"} for parent in concept.broader],
                    "skos:related": [{"@id": f"{SCHEME}:{other}"} for other in concept.related],
                    "dc:type": concept.kind,
                }
                for concept in CONCEPTS
            ],
        ],
    }
