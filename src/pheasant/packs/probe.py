from __future__ import annotations

import logging
import math
import random
from collections.abc import Sequence
from typing import Any

logger = logging.getLogger(__name__)

SENTENCES: tuple[str, ...] = (
    "The invoice is due thirty days after delivery.",
    "How do I reset my password?",
    "def add(a, b): return a + b",
    "Der Vertrag endet am ersten Januar.",
    "Cooling water leaves the exchanger at forty degrees.",
    "La reunión se aplazó hasta el próximo martes.",
    "SELECT name FROM customers WHERE country = 'NO';",
    "The patient reported mild headaches for three days.",
    "Quarterly revenue rose by twelve percent.",
    "Birds migrate south before the first frost.",
    "Error 504: the upstream server did not respond in time.",
    "この文書は社外秘です。",
    "Turn the valve clockwise until it stops.",
    "Both parties agree to keep this information confidential.",
    "The committee rejected the proposal by nine votes to four.",
    "x",
)
MATCH = 0.995
SAMPLE = 64


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    if not any(left) and not any(right):
        return 1.0
    dot = math.fsum(a * b for a, b in zip(left, right, strict=True))
    size = math.sqrt(math.fsum(a * a for a in left)) * math.sqrt(math.fsum(b * b for b in right))
    return dot / size if size and math.isfinite(size) and math.isfinite(dot) else 0.0


def measure(embedder: Any) -> list[list[float]] | None:
    try:
        found = embedder.embed(list(SENTENCES))
    except Exception:  # noqa: BLE001 - no usable model is a reported state
        logger.warning("The embedding model could not embed the test sentences", exc_info=True)
        return None
    if len(found) != len(SENTENCES):
        return None
    return [[float(v) for v in vector] for vector in found]


def matches(theirs: Any, ours: list[list[float]] | None) -> bool:
    if not ours or not isinstance(theirs, list) or len(theirs) != len(ours):
        return False
    try:
        return all(cosine(a, b) >= MATCH for a, b in zip(theirs, ours, strict=True))
    except (TypeError, ValueError):
        return False


def sample_matches(embedder: Any, held: list[tuple[str, list[float]]], seed: str) -> bool:
    if not held:
        return True
    chosen = random.Random(seed).sample(held, min(SAMPLE, len(held)))
    try:
        ours = embedder.embed([text for text, _ in chosen])
    except Exception:  # noqa: BLE001
        logger.warning("The pack's vectors could not be sampled", exc_info=True)
        return False
    return len(ours) == len(chosen) and all(
        cosine(vector, mine) >= MATCH for (_, vector), mine in zip(chosen, ours, strict=True)
    )
