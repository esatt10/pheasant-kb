"""Opt-in, worker-only candidate enrichment with independently checked evidence.

No request handler constructs this object. An operator must supply an approved
provider, a separate validator and a durable budget reservation callback.
Unconfigured or unapproved sources never send document text to a model.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from pheasant.assistant.providers import ProviderError


@dataclass(frozen=True)
class Policy:
    allowed_sources: frozenset[tuple[str, str]]
    max_input_tokens: int
    max_output_tokens: int
    max_cost: float
    timeout_seconds: float = 30.0


def enrich(
    *,
    kb: str,
    source: str,
    units: list[dict],
    policy: Policy | None,
    generate: Callable | None,
    validate: Callable | None,
    reserve: Callable | None,
    lineage_id: str = "",
    revision: str = "",
) -> dict:
    """Produce at most three verified candidates or abstain.

    `reserve(kb, source, input_ceiling, output_ceiling, cost_ceiling)` must
    atomically reserve durable quota before any provider call. Provider callables
    take (system, prompt, max_output_tokens, timeout_seconds) and must implement
    their own network deadline; neither callable receives tools or browse access.
    """
    if (
        policy is None
        or (kb, source) not in policy.allowed_sources
        or generate is None
        or validate is None
        or generate is validate
        or reserve is None
        or not lineage_id
        or not revision
    ):
        return {"status": "not_approved", "questions": []}
    if (
        not 8 <= len(units) <= 24
        or not 1 <= policy.max_input_tokens <= 128000
        or not 1 <= policy.max_output_tokens <= 4096
        or not math.isfinite(policy.max_cost)
        or not 0 < policy.max_cost <= 100
        or not math.isfinite(policy.timeout_seconds)
        or not 0 < policy.timeout_seconds <= 120
    ):
        return {"status": "invalid_budget_or_units", "questions": []}
    if any(
        not isinstance(u, dict)
        or set(u) != {"chunk_id", "text"}
        or not isinstance(u["chunk_id"], str)
        or not u["chunk_id"]
        or not isinstance(u["text"], str)
        or len(u["text"].encode()) > 16384
        for u in units
    ):
        return {"status": "invalid_units", "questions": []}
    ids = {u["chunk_id"]: u["text"] for u in units}
    if len(ids) != len(units):
        return {"status": "invalid_units", "questions": []}
    prompt = json.dumps({"units": units}, ensure_ascii=False)
    # UTF-8 bytes conservatively upper-bound token count for supported text.
    if len(prompt.encode()) > policy.max_input_tokens:
        return {"status": "budget_exceeded", "questions": []}
    # One generation plus at most three independent checks.
    if not reserve(
        kb, source, policy.max_input_tokens * 4, policy.max_output_tokens * 4, policy.max_cost
    ):
        return {"status": "budget_exceeded", "questions": []}
    deadline = time.monotonic() + policy.timeout_seconds
    try:
        raw = generate(
            "Return JSON only: {questions:[{question,answer,chunk_id,start,end,intent}]}. "
            "intent has strings operation, subject, conditions, polarity. "
            "Give zero to three standalone questions; offsets are UTF-8 bytes, "
            "and the answer must appear literally in the quoted span.",
            prompt,
            policy.max_output_tokens,
            policy.timeout_seconds,
        )
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"questions"}:
            raise ValueError("invalid candidate envelope")
        candidates = data["questions"]
        if not isinstance(candidates, list) or len(candidates) > 3:
            raise ValueError("invalid candidate count")
        accepted = []
        seen_ids = set()
        for row in candidates:
            if not isinstance(row, dict) or set(row) != {
                "question",
                "answer",
                "chunk_id",
                "start",
                "end",
                "intent",
            }:
                raise ValueError("invalid candidate")
            question, answer, chunk = row["question"], row["answer"], row["chunk_id"]
            start, end = row["start"], row["end"]
            intent = row["intent"]
            if (
                not isinstance(question, str)
                or not 1 <= len(question) <= 512
                or not isinstance(answer, str)
                or not 1 <= len(answer) <= 512
                or chunk not in ids
                or type(start) is not int
                or type(end) is not int
                or not isinstance(intent, dict)
                or set(intent) != {"operation", "subject", "conditions", "polarity"}
                or any(not isinstance(v, str) or len(v) > 256 for v in intent.values())
                or not intent["operation"].strip()
                or not intent["subject"].strip()
                or intent["polarity"] not in {"positive", "negative"}
            ):
                raise ValueError("invalid candidate fields")
            raw_text = ids[chunk].encode()
            if not 0 <= start < end <= len(raw_text) or end - start > 4096:
                raise ValueError("invalid evidence span")
            quote = raw_text[start:end].decode()
            if (
                len(json.dumps({"question": question, "quote": quote}, ensure_ascii=False).encode())
                > policy.max_input_tokens
            ):
                raise ValueError("validator input exceeds budget")
            if answer.casefold() not in quote.casefold():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("enrichment timed out")
            verdict = json.loads(
                validate(
                    "Independently answer the question using only the quote. Return JSON "
                    "{supported:boolean,answer:string,"
                    "intent:{operation,subject,conditions,polarity}}; "
                    "independently identify intent and preserve units, numbers and polarity.",
                    json.dumps({"question": question, "quote": quote}, ensure_ascii=False),
                    policy.max_output_tokens,
                    remaining,
                )
            )
            if (
                not isinstance(verdict, dict)
                or set(verdict) != {"supported", "answer", "intent"}
                or verdict["supported"] is not True
                or not isinstance(verdict["answer"], str)
                or verdict["answer"].strip().casefold() != answer.strip().casefold()
                or not isinstance(verdict["intent"], dict)
                or set(verdict["intent"]) != set(intent)
                or any(
                    not isinstance(verdict["intent"][k], str)
                    or verdict["intent"][k].strip().casefold() != v.strip().casefold()
                    for k, v in intent.items()
                )
            ):
                continue
            normalized = {k: " ".join(v.casefold().split()) for k, v in intent.items()}
            identity = hashlib.sha256(
                json.dumps([lineage_id, normalized], sort_keys=True).encode()
            ).hexdigest()
            if identity in seen_ids:
                continue
            seen_ids.add(identity)
            span_digest = "sha256:" + hashlib.sha256(quote.encode()).hexdigest()
            answer_revision = "sha256:" + hashlib.sha256(answer.encode()).hexdigest()
            evidence_revision = (
                "sha256:"
                + hashlib.sha256(
                    json.dumps([revision, chunk, start, end, span_digest]).encode()
                ).hexdigest()
            )
            accepted.append(
                {
                    "schema": "pheasant.question-companion.v1",
                    "id": "q_" + identity,
                    "question": question,
                    "minimal_answer": answer,
                    "section": "",
                    "kind": "model",
                    "language": "en",
                    "intent": normalized,
                    "label_revision": 1,
                    "answer_revision": answer_revision,
                    "evidence_revision": evidence_revision,
                    "generation": {"method": "model", "version": "model-v1"},
                    "validation": {
                        "method": "independent_model",
                        "version": "model-v1",
                        "decision": "supported",
                    },
                    "evidence": [
                        {
                            "chunk_id": chunk,
                            "span_digest": span_digest,
                            "locator": {
                                "kind": "text_span",
                                "unit": "utf8_byte",
                                "start": start,
                                "end": end,
                            },
                        }
                    ],
                    "fidelity": "independently_validated",
                }
            )
        return {"status": "ready" if accepted else "no_supported_questions", "questions": accepted}
    except (ValueError, TypeError, KeyError, UnicodeError, TimeoutError, ProviderError):
        return {"status": "invalid_or_unavailable", "questions": []}


def configured_enrich(
    state, kb, source, units, lineage_id, revision, *, path=None, guard_policy=None
):
    """Load an operator-owned policy and make budgeted calls only for its allowlist.

    The worker supplies the authoritative KB/source, current revision, and the
    committed chunks. No request-supplied model or provider choice is used.
    """
    import os
    import uuid
    from datetime import UTC, datetime
    from pathlib import Path
    from urllib.parse import urlparse

    from pheasant.assistant import providers
    from pheasant.companion_rules import _SKIP
    from pheasant.persistence.question_companions import reserve_budgets
    from pheasant.security.content_guard import Scanner

    policy_path = os.environ.get("PHEASANT_QUESTION_COMPANION_POLICY")
    if (
        not policy_path
        or guard_policy is None
        or not isinstance(path, str)
        or not path
        or _SKIP.search(path)
    ):
        return {"status": "not_approved", "questions": []}
    try:
        config = json.loads(Path(policy_path).read_text(encoding="utf-8"))
        scanner = Scanner(guard_policy, salt="question-enrichment")
        if not isinstance(units, list) or any(
            not isinstance(unit, dict) or not isinstance(unit.get("text"), str) for unit in units
        ):
            return {"status": "invalid_units", "questions": []}
        if any(any(scanner._matches(unit.get("text", ""))) for unit in units):
            return {"status": "sensitive", "questions": []}
        allowed = frozenset((str(v["kb"]), str(v["source"])) for v in config["allow"])
        if (kb, source) not in allowed or config["provider"] not in {"openai", "azure"}:
            return {"status": "not_approved", "questions": []}
        base = config.get("base_url")
        if config["provider"] == "openai" and base:
            return {"status": "not_approved", "questions": []}
        if config["provider"] == "azure":
            parsed = urlparse(base or "")
            host = parsed.hostname or ""
            if (
                parsed.scheme != "https"
                or parsed.username
                or parsed.password
                or parsed.port
                or not host.endswith((".openai.azure.com", ".services.ai.azure.com"))
            ):
                return {"status": "not_approved", "questions": []}
        key = os.environ.get(config["api_key_env"], "")
        validator_model = config.get("validator_model")
        if (
            not key
            or config.get("validator_approved") is not True
            or not isinstance(validator_model, str)
            or not validator_model.strip()
            or len(validator_model) > 128
        ):
            return {"status": "not_approved", "questions": []}
        policy = Policy(
            allowed,
            int(config["max_input_tokens"]),
            int(config["max_output_tokens"]),
            float(config["max_cost_per_job"]),
            float(config.get("timeout_seconds", 30)),
        )
        if not math.isfinite(policy.max_cost) or not math.isfinite(policy.timeout_seconds):
            raise ValueError("invalid budget")
        # Reserve worst-case list of one generation plus three independent checks.
        # Per-token rates are operator-supplied upper bounds, in microdollars/million.
        in_rate = int(config["input_rate_micros_per_million"])
        out_rate = int(config["output_rate_micros_per_million"])
        in_cap, out_cap = int(config["daily_input_tokens"]), int(config["daily_output_tokens"])
        cost_cap = int(config["daily_cost_micros"])
        if min(in_rate, out_rate, in_cap, out_cap, cost_cap) <= 0:
            raise ValueError("invalid budget")
        request = uuid.uuid4().hex
        window = datetime.now(UTC).date().isoformat()

        def reserve(budget_kb, budget_source, input_tokens, output_tokens, max_cost):
            # Include system-prompt overhead for each of the four calls.
            input_tokens += 8192
            cost = math.ceil((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000)
            if cost > max_cost * 1_000_000:
                return False
            prefix = json.dumps([window, budget_kb, budget_source], separators=(",", ":"))
            return reserve_budgets(
                state,
                request,
                [
                    (prefix + suffix, cap, amount)
                    for suffix, cap, amount in (
                        (":in", in_cap, input_tokens),
                        (":out", out_cap, output_tokens),
                        (":cost", cost_cap, max(1, cost)),
                    )
                ],
            )

        def provider_call(system, prompt, max_output_tokens, timeout, model):
            return providers.complete(
                config["provider"],
                api_key=key,
                system=system,
                prompt=prompt,
                model=model,
                base_url=config.get("base_url"),
                max_output_tokens=max_output_tokens,
                timeout=timeout,
                json_mode=True,
                reasoning_effort="low",
            )

        def call(system, prompt, max_output_tokens, timeout):
            return provider_call(system, prompt, max_output_tokens, timeout, "gpt-6-luna")

        def validate(system, prompt, max_output_tokens, timeout):
            return provider_call(system, prompt, max_output_tokens, timeout, validator_model)

        result = enrich(
            kb=kb,
            source=source,
            units=units,
            policy=policy,
            generate=call,
            validate=validate,
            reserve=reserve,
            lineage_id=lineage_id,
            revision=revision,
        )
        if any(
            any(scanner._matches(question.get(field, "")))
            for question in result["questions"]
            for field in ("question", "minimal_answer")
        ):
            return {"status": "sensitive", "questions": []}
        return result
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return {"status": "not_approved", "questions": []}
