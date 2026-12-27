from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Any

from pheasant.registry.kb_names import owner_of
from pheasant.services import kb_scope
from pheasant_gtm import enrichment
from pheasant_gtm.catalog import Enrichment, FieldSpec
from pheasant_gtm.guard import suspicious

logger = logging.getLogger(__name__)

VERSION = 3
JUDGED = 2
PARSED = 2
READY_SHARE = 0.8
RESEARCH_OPTIONS = {
    "staged_retrieval": False,
    "defer_graph_until_insufficient": False,
    "combine_grade_and_answer": False,
    "grade_evidence": True,
    "planned_queries": 6,
    "followup_queries": 3,
    "max_rounds": 3,
    "per_query_results": 10,
    "max_context_passages": 24,
}
RESEARCH_FIELDS = 4
RESEARCHED = 1
_ANSWER_SLOTS = threading.BoundedSemaphore(
    max(1, int(os.getenv("PHEASANT_GTM_ANSWER_SLOTS", "4") or 4))
)
DECISION_MODELS = ("ms-decision-1-1", "ms-decision-1")
WRITER_MODEL = "gpt-6-luna"
ESCALATION_MODEL = "gpt-6.1-terra"
_PAGE_KEY = re.compile(r"-([0-9a-f]{24})\.txt$")
_MARKER = re.compile(r"\[(\d{1,3})\]")
_FIGURE = re.compile(r"\[fig:\d+\]")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s.*$", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.M)
_PLAIN = (
    " Answer from the cited sources only, in plain prose for a sales team: no headings, "
    "no lists, no links. If the sources do not say, say so in one sentence."
)
_LISTED = (
    " Answer from the cited sources only, for a sales team, as a list: one line per "
    "item, each starting with '- ', then the item's short name, a colon, and one "
    "sentence on what it is, citing its sources. No headings, no links, at most 10 "
    "items. If the sources do not say, say so in one sentence."
)
_ITEM = re.compile(r"^(?P<name>[^:–—]{2,80}?)\s*(?::|\s[-–—]\s)\s*\S")
_ITEM_LIMIT = 12
_UNSAID = re.compile(
    r"\b(?:sources?|passages?|pages?|documents?)\b[^.]{0,40}?\b(?:do|does|did)\s+not\b"
    r"|\bnot\s+(?:identif|name|specif|state|mention|list|say|describe)",
    re.I,
)


@dataclass(frozen=True)
class Template:
    search: str
    question: str
    words: int = 150


TEMPLATES = {
    "description": Template(
        "what the company does: its core business, main products and services, "
        "customers, and how it makes money",
        "What does {company} do? Describe its core business, its main products, services "
        "or operations, who it serves and how it makes money, in one or two paragraphs.",
        words=220,
    ),
    "about": Template(
        "company overview: history, size, headquarters, operating divisions, locations, "
        "ownership and scale",
        "Give an overview of {company} beyond what it sells: its history, scale, "
        "headquarters, operating divisions or footprint, and ownership where sourced.",
        words=200,
    ),
    "business_activities": Template(
        "business activities and operations the company carries out",
        "What business activities and operations does {company} carry out?",
    ),
    "products_services": Template(
        "products, services, platforms and offerings the company sells",
        "Which products, services or platforms does {company} itself offer? "
        "Name them and say what each is for.",
        words=200,
    ),
    "customer_segments": Template(
        "customers, industries, markets and segments the company serves",
        "Which customers, industries and market segments does {company} serve? "
        "Label any named customer as an example.",
    ),
    "support_services": Template(
        "support, implementation, training, professional and managed services offered",
        "What support, implementation, training or managed services does {company} offer?",
    ),
    "technology_stack": Template(
        "technology, software platforms and systems the company uses or builds on",
        "Which technologies, platforms and systems does {company} use, build on or "
        "integrate with, and for what? Distinguish internal use, product architecture, "
        "integrations and hiring.",
        words=200,
    ),
    "capabilities_in_development": Template(
        "new capabilities, initiatives, investments and products in development",
        "What capabilities, initiatives or products is {company} developing or investing in?",
    ),
    "service_need_hypotheses": Template(
        "challenges, initiatives, hiring and changes that could create a need for outside services",
        "Based only on documented initiatives, hiring or changes at {company}, what needs for "
        "outside services might it have? Phrase each as a qualified possibility and name the "
        "evidence that suggests it.",
    ),
}


def listed(spec: FieldSpec) -> bool:
    return bool(spec.multiple) and spec.type == "text" and not spec.options


def template(spec: FieldSpec) -> Template:
    built_in = TEMPLATES.get(spec.key)
    if built_in is not None:
        return built_in
    definition = " ".join(spec.definition.split())
    return Template(definition, f"For {{company}}: {definition}")


@dataclass
class Budget:
    remaining: int
    used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def take(self) -> bool:
        with self._lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            self.used += 1
            return True


@dataclass(frozen=True)
class Models:
    writer: str | None
    decision: str | None
    escalation: str | None

    def key(self) -> list:
        return [self.writer, self.decision, self.escalation]


def _catalog_id(entries, requested: str | None, model: str) -> str | None:
    if requested in (None, "off"):
        return None
    if requested != "auto":
        return requested if any(entry.id == requested for entry in entries) else None
    wanted = model.casefold()
    for entry in entries:
        if wanted in {str(entry.model).casefold(), str(entry.id).casefold()}:
            return entry.id
    return None


def models(config, policy: Enrichment) -> Models:
    catalog = getattr(config, "models", None)
    chat = list(getattr(catalog, "chat", ()) or ())
    decisions = list(getattr(catalog, "decisions", ()) or ())
    escalation = _catalog_id(chat, policy.escalation_model, ESCALATION_MODEL)
    return Models(
        writer=_catalog_id(chat, policy.model, WRITER_MODEL),
        decision=next(
            filter(
                None,
                (_catalog_id(decisions, policy.decision_model, name) for name in DECISION_MODELS),
            ),
            None,
        ),
        escalation=escalation,
    )


def selectable(config) -> Any:
    catalog = getattr(config, "models", None)
    if catalog is None or getattr(catalog, "selectable", True):
        return config
    view = copy.copy(config)
    view.models = replace(catalog, selectable=True)
    return view


def writer_available(config, writer: str | None) -> bool:
    from pheasant.assistant.answering import resolve_llm
    from pheasant.connections import environment
    from pheasant.services import models as model_catalog

    assistant = getattr(config, "assistant", None)
    if assistant is None or not getattr(assistant, "enabled", True):
        return False
    try:
        llm = resolve_llm(model_catalog.config_for(config, writer), env=environment())
    except (model_catalog.UnknownModel, model_catalog.ModelSelectionDisabled):
        return False
    return llm is not None and llm.available()


def classifier(config, state, policy: Enrichment) -> Any:
    if config is None or not policy.enabled or not policy.native:
        return None
    from pheasant.assistant.answering import resolve_llm
    from pheasant.assistant.decisions import resolve_decider
    from pheasant.connections import environment
    from pheasant.services import models as model_catalog

    try:
        config = selectable(model_catalog.effective_config(config, state))
        chosen = models(config, policy)
        if chosen.decision is None:
            return None
        view = model_catalog.config_for(config, chosen.writer, chosen.decision)
        env = environment()
        llm = resolve_llm(view, env=env)
        decider = resolve_decider(view.assistant, llm, env) if llm is not None else None
    except Exception:  # noqa: BLE001 - the rules still classify, more cautiously
        logger.warning("GTM could not reach the NAICS judge", exc_info=True)
        return None
    return decider


def page_prefix(company: str | None) -> str:
    return f"{company}/pages" if company else "pages"


def indexed_pages(state, source: str, prefix: str) -> dict[str, str]:
    rows = state.rows(
        "SELECT relative_path, sha256 FROM artifacts "
        "WHERE source_id=? AND substr(relative_path,1,?)=?",
        (source, len(prefix) + 1, f"{prefix}/"),
    )
    found = {}
    for row in rows:
        if match := _PAGE_KEY.search(row["relative_path"] or ""):
            found[match.group(1)] = row["sha256"] or ""
    return found


def ready(pages: dict, indexed: dict[str, str]) -> bool:
    if not pages:
        return False
    current = sum(indexed.get(key) == page["sha256"] for key, page in pages.items())
    return current >= max(1, READY_SHARE * len(pages))


def seed_vectors(state, searcher, searches: list[str]) -> int:
    vector = getattr(searcher, "vector", None)
    if vector is None or not searches:
        return 0
    space = json.dumps(list(vector.embedding_identity()), separators=(",", ":"))
    wanted = [text for text in dict.fromkeys(searches) if vector.cached_query_vector(text) is None]
    if not wanted:
        return 0
    stored: dict[str, list[float]] = {}
    try:
        rows = state.rows(
            "SELECT query, vector_json FROM gtm_query_vectors WHERE space=?", (space,)
        )
        stored = {row["query"]: json.loads(row["vector_json"]) for row in rows}
    except Exception:  # noqa: BLE001 - a cache read never fails a description
        logger.debug("GTM query vectors unavailable", exc_info=True)
    for text in wanted:
        if text in stored:
            vector.seed_query_vector(text, stored[text])
    missing = [text for text in wanted if text not in stored]
    if not missing:
        return 0
    embedded = vector.embed_queries(missing)
    for text, values in zip(missing, embedded, strict=True):
        try:
            state.execute(
                "INSERT INTO gtm_query_vectors(space, query, vector_json) VALUES(?,?,?) "
                "ON CONFLICT DO NOTHING",
                (space, text, json.dumps(values, separators=(",", ":"))),
            )
        except Exception:  # noqa: BLE001 - see above
            logger.debug("GTM query vector not stored", exc_info=True)
    return len(missing)


def _rejected(payload: dict) -> bool:
    judged = payload.get("decisions") or {}
    return bool(payload.get("degraded") or judged.get("accepted") is False)


def _thin(payload: dict) -> bool:
    judged = payload.get("decisions") or {}
    return (
        payload.get("termination_reason") == "insufficient_evidence"
        and not payload.get("retrieval_arm_failures")
        and judged.get("accepted") is True
    )


def _ask(context, request) -> dict | None:
    from pheasant.services.assistant import answer
    from pheasant.services.errors import ServiceError

    try:
        with _ANSWER_SLOTS:
            with kb_scope.bound_owner(context.state, str(request.knowledge_base)):
                payload = answer(context, request)
    except ServiceError as exc:
        logger.warning("GTM description not answered: %s", exc)
        return None
    if isinstance(payload, dict) and payload.get("error"):
        logger.warning("GTM description not answered: the workflow failed (%s)", payload["error"])
        return None
    return payload


def _researched(request):
    return replace(
        request, options={**(request.options or {}), **RESEARCH_OPTIONS}, exclude_documents=None
    )


def secondary_pages(pages: dict, indexed: dict[str, str], prefix: str) -> list[str] | None:
    from pheasant.services.scope import MAX_EXCLUDE_NAMES
    from pheasant_gtm.credibility import SECONDARY
    from pheasant_gtm.web_archive import page_file

    held = [key for key in sorted(pages) if key in indexed]
    secondary = [key for key in held if pages[key].get("standing") in SECONDARY]
    if not secondary or len(secondary) == len(held):
        return None
    return [f"{prefix}/{page_file(key, pages[key]['url'])}" for key in secondary][
        :MAX_EXCLUDE_NAMES
    ]


def _standing(payload: dict, claims: list) -> tuple:
    return (not _rejected(payload), _thin(payload), len(claims))


def _weak(payload: dict, claims: list) -> bool:
    return _rejected(payload) or not claims


def _cited_urls(payload: dict, pages: dict) -> list[str]:
    urls = []
    for cite in payload.get("citations") or []:
        if not isinstance(cite, dict):
            continue
        match = _PAGE_KEY.search(str(cite.get("relative_path") or ""))
        if match and match.group(1) in pages:
            urls.append(pages[match.group(1)]["url"])
    return list(dict.fromkeys(urls))


_CLAUSE = re.compile(r";\s*|,?\s+(?:but|though|although|however)\s+|\.\s+(?=\S)", re.I)


def _said(line: str) -> str | None:
    match = _ITEM.match(line)
    if not match:
        return None if _UNSAID.search(line) else line
    head = line[: match.end() - 1]
    clauses = [part.strip(" .,") for part in _CLAUSE.split(line[match.end() - 1 :])]
    kept = [part for part in clauses if part and not _UNSAID.search(part)]
    if not kept:
        return None
    return f"{head}{'; '.join(kept)}."


def _item(text: str) -> str | None:
    match = _ITEM.match(text)
    name = match.group("name") if match else ""
    name = " ".join(name.split()).strip(" .;,'\"")
    return name if 2 <= len(name) <= 80 else None


def _units(text: str, as_items: bool) -> list[str]:
    if as_items and (lines := [line for line in text.splitlines() if _BULLET.match(line)]):
        return lines
    return re.split(r"\n\s*\n", text)


def _claims(
    payload: dict,
    pages: dict,
    outcomes: dict[str, dict],
    company: str,
    *,
    as_items: bool = False,
) -> list[dict]:
    by_index = {
        int(cite["index"]): cite
        for cite in payload.get("citations") or []
        if isinstance(cite, dict) and isinstance(cite.get("index"), int)
    }
    text = _FIGURE.sub("", str(payload.get("answer") or ""))
    text = _HEADING.sub("", text).replace("**", "")
    claims = []
    names: set[str] = set()
    for paragraph in _units(text, as_items):
        paragraph = " ".join(_BULLET.sub("", paragraph).split())
        cites, seen = [], set()
        for number in _MARKER.findall(paragraph):
            cite = by_index.get(int(number))
            match = _PAGE_KEY.search(str((cite or {}).get("relative_path") or ""))
            if not match or match.group(1) not in pages or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            url = pages[match.group(1)]["url"]
            outcome = outcomes.get(url, {})
            cites.append(
                {
                    "url": url,
                    "source": outcome.get("kind") or "official",
                    "published": outcome.get("published"),
                    "quote": " ".join(str(cite.get("snippet") or "").split())[:400],
                }
            )
        clean = " ".join(_MARKER.sub("", paragraph).split()).replace(" .", ".")
        if as_items and (clean := _said(clean)) is None:
            continue
        if len(clean) < 24 or not cites or suspicious(clean):
            continue
        claim = {"text": clean, "citations": cites}
        name = _item(clean) if as_items else None
        if name and not suspicious(name) and name.lower() not in names:
            if len(names) < _ITEM_LIMIT:
                names.add(name.lower())
                claim["item"] = name
        claims.append(claim)
    return claims


def _still_cited(claims: list[dict] | None, pages: dict) -> list[dict]:
    held = {page.get("url") for page in pages.values() if isinstance(page, dict)}
    return [
        claim
        for claim in claims or []
        if claim.get("citations") and all(cite["url"] in held for cite in claim["citations"])
    ]


def _nothing() -> dict:
    return {"status": "not_applicable", "fields": {}, "native_fields": [], "answers": {}}


def describe(
    config,
    state,
    searcher,
    policy: Enrichment,
    specs: list[FieldSpec],
    report: dict,
    publication: dict,
    pages: dict,
    cache: dict,
    *,
    source: str,
    company_id: str | None,
    budget: Budget,
) -> dict | None:
    if not policy.enabled or not policy.native or searcher is None or config is None:
        return _nothing()
    from pheasant.services import ServiceContext
    from pheasant.services import models as model_catalog
    from pheasant.services.assistant import AnswerRequest

    config = selectable(model_catalog.effective_config(config, state))
    chosen = models(config, policy)
    company = publication.get("company") or report.get("company") or company_id or ""
    wanted = [
        spec
        for spec in specs
        if enrichment.narrative(spec)
        and (not policy.native_fields or spec.key in policy.native_fields)
        and (report["fields"].get(spec.key) or {}).get("status") not in {"not_applicable"}
    ]
    if not wanted or not company or suspicious(company):
        return _nothing()
    if not writer_available(config, chosen.writer):
        return _nothing()
    prefix = page_prefix(company_id)
    indexed = indexed_pages(state, source, prefix)
    if not ready(pages, indexed):
        return None
    digest = sha256(json.dumps(sorted(indexed.items())).encode()).hexdigest()
    keys = {
        spec.key: sha256(
            json.dumps(
                [VERSION, chosen.key(), spec.model_dump(mode="json"), company, digest],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        for spec in wanted
    }
    previous = cache or {}
    fields: dict[str, list] = {}
    answers: dict[str, dict] = {}
    for spec in wanted:
        trace = previous.get("answers", {}).get(spec.key, {"cached": True})
        publishable = trace.get("accepted") is True or bool(trace.get("thin"))
        held = previous.get("fields", {}).get(spec.key)
        stale = (
            (trace.get("accepted") is False and not publishable and trace.get("judged") != JUDGED)
            or (publishable and not held and trace.get("parsed") != PARSED)
            or (
                "accepted" in trace
                and (trace.get("accepted") is False or not held)
                and trace.get("researched") != RESEARCHED
            )
        )
        if previous.get("field_keys", {}).get(spec.key) == keys[spec.key] and not stale:
            if claims := previous.get("fields", {}).get(spec.key):
                fields[spec.key] = claims
            answers[spec.key] = trace
    todo = [spec for spec in wanted if spec.key not in answers]
    research = Budget(RESEARCH_FIELDS)
    secondary = secondary_pages(pages, indexed, prefix)
    outcomes = {row["url"]: row for row in report.get("source_outcomes", [])}
    context = ServiceContext(config=config, state=state, searcher=searcher)
    embedded = seed_vectors(state, searcher, [template(spec).search for spec in todo])
    for spec in todo:
        asked = template(spec)
        escalate = spec.key in set(policy.escalate_fields)
        as_items = listed(spec)
        request = AnswerRequest(
            question=asked.question.replace("{company}", company)
            + (_LISTED if as_items else _PLAIN),
            knowledge_base=owner_of(source, config.knowledge_base_id),
            source_name=source,
            path_prefix=prefix,
            exclude_documents=secondary,
            depth="short",
            intent="knowledge",
            visual="none",
            save=False,
            artifacts="exclude",
            channel="gtm",
            reuse="off",
            complete_search=True,
            model=chosen.writer,
            decision_model=chosen.decision,
            options={
                **({"decisions": "beta"} if chosen.decision else {}),
                "search_question": asked.search,
                "answer_max_words": {"short": asked.words},
                "output_tokens_by_depth": {"short": max(512, asked.words * 4)},
            },
        )
        payload = _ask(context, request)
        trace: dict[str, Any] = {}
        escalating = bool(
            escalate
            and chosen.escalation
            and (payload is None or _rejected(payload))
            and budget.take()
        )
        if payload is not None:
            first = _claims(payload, pages, outcomes, company, as_items=as_items)
            deepened = False
            if not escalating and _weak(payload, first) and research.take():
                deeper = _ask(context, _researched(request))
                deepened = True
                if deeper is not None:
                    found = _claims(deeper, pages, outcomes, company, as_items=as_items)
                    if _standing(deeper, found) > _standing(payload, first):
                        payload = deeper
            trace = {
                "models": payload.get("models"),
                "accepted": not _rejected(payload),
                "judged": JUDGED,
                "parsed": PARSED,
                "steps": [step.get("name") for step in payload.get("steps") or []][:16],
                "researched": RESEARCHED,
            }
            if deepened:
                trace["deepened"] = True
        if escalating:
            stronger = _ask(context, _researched(replace(request, model=chosen.escalation)))
            if stronger is not None and (payload is None or not _rejected(stronger)):
                payload = stronger
                trace = {
                    "models": stronger.get("models"),
                    "accepted": not _rejected(stronger),
                    "judged": JUDGED,
                    "parsed": PARSED,
                    "researched": RESEARCHED,
                    "deepened": True,
                    "escalated": True,
                }
        if payload is None:
            continue
        answers[spec.key] = trace
        if _rejected(payload) and _thin(payload):
            trace["thin"] = True
        elif _rejected(payload):
            if kept := _still_cited(previous.get("fields", {}).get(spec.key), pages):
                fields[spec.key] = kept
                trace["kept"] = True
            continue
        if claims := _claims(payload, pages, outcomes, company, as_items=as_items):
            fields[spec.key] = claims
    return {
        "status": "enriched" if fields else "no_verified_claims",
        "model": chosen.writer or WRITER_MODEL,
        "fields": fields,
        "native_fields": sorted(fields),
        "thin_fields": sorted(key for key in fields if (answers.get(key) or {}).get("thin")),
        "answers": answers,
        "field_keys": {key: value for key, value in keys.items() if key in answers},
        "embedded_queries": embedded,
    }


CLASSIFY = Template(
    "the company's main line of business: what it makes, sells, provides or operates, and for whom",
    "What is {company}'s main line of business? In two or three sentences, say what it "
    "makes, sells, provides or operates and for whom, starting with its primary activity.",
    words=90,
)
CLASSIFIED = 3
UNSETTLED_REVISION = 1


def has_stated_classification(report: dict) -> bool:
    return (report.get("classification") or {}).get("source") in {
        "operator",
        "reported",
        "manual",
    }


def classify(
    config,
    state,
    searcher,
    policy: Enrichment,
    report: dict,
    pages: dict,
    cache: dict,
    *,
    source: str,
    company_id: str | None,
) -> dict | None:
    if has_stated_classification(report):
        return None
    provisional = report.get("classification") or {}
    if not policy.enabled or not policy.native or searcher is None or config is None:
        return None
    from pheasant.services import ServiceContext
    from pheasant.services import models as model_catalog
    from pheasant.services.assistant import AnswerRequest
    from pheasant_gtm import naics, workflow

    config = selectable(model_catalog.effective_config(config, state))
    chosen = models(config, policy)
    company = report.get("company") or company_id or ""
    if not company or suspicious(company) or chosen.decision is None:
        return None
    if not writer_available(config, chosen.writer):
        return None
    prefix = page_prefix(company_id)
    indexed = indexed_pages(state, source, prefix)
    if not ready(pages, indexed):
        return None
    digest = sha256(json.dumps(sorted(indexed.items())).encode()).hexdigest()
    key = sha256(
        json.dumps(
            [CLASSIFIED, chosen.key(), company, digest, provisional.get("code")], sort_keys=True
        ).encode()
    ).hexdigest()
    if (
        cache
        and cache.get("key") == key
        and (cache.get("classification") or cache.get("unsettled_revision") == UNSETTLED_REVISION)
    ):
        return cache
    context = ServiceContext(config=config, state=state, searcher=searcher)
    seed_vectors(state, searcher, [CLASSIFY.search])
    request = AnswerRequest(
        question=CLASSIFY.question.replace("{company}", company) + _PLAIN,
        knowledge_base=owner_of(source, config.knowledge_base_id),
        source_name=source,
        path_prefix=prefix,
        depth="short",
        intent="knowledge",
        visual="none",
        save=False,
        artifacts="exclude",
        channel="gtm",
        reuse="off",
        complete_search=True,
        model=chosen.writer,
        decision_model=chosen.decision,
        options={
            "decisions": "beta",
            "search_question": CLASSIFY.search,
            "answer_max_words": {"short": CLASSIFY.words},
            "output_tokens_by_depth": {"short": max(512, CLASSIFY.words * 4)},
            **RESEARCH_OPTIONS,
        },
    )
    payload = _ask(context, request)
    if payload is None:
        return None
    trace: dict[str, Any] = {
        "accepted": not _rejected(payload),
        "thin": _thin(payload),
        "models": payload.get("models"),
    }
    result = {
        "key": key,
        "classification": None,
        "trace": trace,
        "unsettled_revision": UNSETTLED_REVISION,
    }
    if _rejected(payload) and not _thin(payload):
        return result
    text = _HEADING.sub("", _FIGURE.sub("", str(payload.get("answer") or "")))
    statement = " ".join(_MARKER.sub("", text).replace("**", "").split())
    urls = _cited_urls(payload, pages)
    if len(statement) < 24 or not urls:
        return result
    sentences = [part for part in re.split(r"(?<=[.!?])\s+", statement) if part]
    quotes = [
        " ".join(str(cite.get("snippet") or "").split())[:400]
        for cite in payload.get("citations") or []
        if isinstance(cite, dict) and cite.get("snippet")
    ]
    decider = classifier(config, state, policy)
    if decider is None:
        return result
    review = workflow.descend_naics(
        decider, [statement, *sentences[:3], *quotes][:12], company=company
    )
    trace["review"] = review
    if review.get("status") != "proposed":
        if review.get("status") == "decision_unavailable":
            return None
        return result
    code, probability = review["code"], float(review["probability"])
    held = provisional.get("code")
    if held in naics.titles() and held != code and naics.contains(code, held):
        trace["confirmed"] = held
        return result
    titles = naics.titles()
    by_depth = {len(level["code"]): float(level["probability"]) for level in review["levels"]}
    sector_p = next(iter(by_depth.values()))
    group_p = by_depth.get(4, by_depth.get(3, sector_p))
    result["classification"] = {
        **naics.classification(code, "proposed"),
        "industry_group": titles.get(code[:4]) if len(code) >= 4 else None,
        "confidence": {
            "sector": sector_p,
            "industry_group": group_p if len(code) >= 3 else None,
            "industry": probability if len(code) == 6 else None,
        },
        "confidence_label": "high" if probability >= 0.8 else "medium",
        "method": "answer",
        "basis": [
            {
                "code": code,
                "title": titles[code],
                "statement": statement[:600],
                "evidence_urls": urls,
            }
        ],
        "alternatives": review.get("split") or [],
        **(
            {"replaced": provisional.get("code")}
            if provisional.get("code") not in (None, code)
            else {}
        ),
    }
    return result
