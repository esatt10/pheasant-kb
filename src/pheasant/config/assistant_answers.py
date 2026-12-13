"""``assistant.conflicts`` and ``assistant.reuse`` — what an answer checks and keeps.

Two small sections in one module for the reason ``assistant_web.py`` exists:
``schema.py`` is at its size ceiling (``tests/test_module_budget.py``), whose
stated remedy is one module per section. ``schema.py`` imports and nests both.
"""

from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin

#: Whether each answer asks if its cited sources disagree (`assistant/conflicts.py`).
CONFLICT_MODES = ("off", "on")
#: Whether a repeated question over unchanged evidence is served again
#: (`services/answer_reuse.py`).
REUSE_MODES = ("off", "auto")


@dataclass
class AssistantConflictSettings(ModelMixin):
    """Say when two cited sources disagree, and keep what was decided.

    ``on`` asks one structured model call per answer over the pairs of cited
    passages no earlier answer judged (``evidence_stances`` keeps each pair's
    verdict while both passages are unchanged), so a repeated question makes no
    call. A pair judged ``conflicting``, ``outdated`` or ``misinformation`` at
    ``threshold`` or above adds a ``conflicts`` block and one note to the
    answer; ``GET /conflicts`` and MCP ``list_conflicts`` are the queue.

    ``off`` (the standalone default) adds nothing to any payload. With no model
    connected the check is skipped and says so; the indexer never judges.
    """

    mode: str = "off"
    #: Pairs of cited documents judged per answer, at most.
    max_pairs: int = 6
    #: The probability at or above which a disagreement is shown.
    threshold: float = 0.6
    #: Characters of each passage the judge reads.
    passage_chars: int = 1200
    max_output_tokens: int = 1200

    def __post_init__(self) -> None:
        if self.mode not in CONFLICT_MODES:
            raise ValueError(f"assistant.conflicts.mode must be one of {', '.join(CONFLICT_MODES)}")
        if not 1 <= int(self.max_pairs) <= 15:
            raise ValueError("assistant.conflicts.max_pairs must be between 1 and 15")
        if not 0.0 <= float(self.threshold) <= 1.0:
            raise ValueError("assistant.conflicts.threshold must be between 0 and 1")
        if not 200 <= int(self.passage_chars) <= 8000:
            raise ValueError("assistant.conflicts.passage_chars must be between 200 and 8000")


@dataclass
class AssistantReuseSettings(ModelMixin):
    """Serve a repeated question again when it finds exactly the same evidence.

    ``auto`` stores each answer with the fingerprint of the evidence its
    question finds (the watched questions' fingerprint), and a later identical
    question by the same person, in the same scope, whose search finds the same
    documents at the same versions gets that answer with no model call. A sync
    that changes a stored answer's documents removes it. Follow-ups, live
    sources, web research, attachments, ``explain`` and ``reuse: off`` are
    always answered fresh. An Admin changes ``mode`` and ``ttl_seconds`` at
    runtime (``PUT /assistant/reuse/settings``, MCP ``configure_answer_reuse``).
    """

    mode: str = "off"
    #: How long a stored answer may be served, at most.
    ttl_seconds: int = 86400

    def __post_init__(self) -> None:
        if self.mode not in REUSE_MODES:
            raise ValueError(f"assistant.reuse.mode must be one of {', '.join(REUSE_MODES)}")
        if not 60 <= int(self.ttl_seconds) <= 30 * 86400:
            raise ValueError("assistant.reuse.ttl_seconds must be between 60 and 2592000")
