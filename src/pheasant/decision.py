from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict, runtime_checkable


class EmptyGateSet(ValueError): ...


@runtime_checkable
class GateLike(Protocol):
    @property
    def passed(self) -> bool: ...


class GateDict(TypedDict, total=False):
    gate_id: str
    passed: bool
    blocking: bool
    summary: str
    observed: Any
    threshold: Any
    evidence: dict[str, Any]


@dataclass(frozen=True)
class Gate:
    gate_id: str
    passed: bool
    summary: str = ""
    observed: Any = None
    threshold: Any = None
    blocking: bool = True
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> GateDict:
        payload: GateDict = {
            "gate_id": self.gate_id,
            "passed": self.passed,
            "blocking": self.blocking,
            "summary": self.summary,
            "observed": self.observed,
            "threshold": self.threshold,
        }
        if self.evidence:
            payload["evidence"] = dict(self.evidence)
        return payload


def _passed(gate: GateLike | Mapping[str, Any]) -> bool:
    if isinstance(gate, Mapping):
        return bool(gate.get("passed"))
    return bool(gate.passed)


def _blocking(gate: GateLike | Mapping[str, Any]) -> bool:
    if isinstance(gate, Mapping):
        return bool(gate.get("blocking", True))
    return bool(getattr(gate, "blocking", True))


def _gate_id(gate: GateLike | Mapping[str, Any]) -> str:
    if isinstance(gate, Mapping):
        return str(gate.get("gate_id", ""))
    return str(getattr(gate, "gate_id", ""))


class GateSet:
    __slots__ = ("_gates",)

    def __init__(self, gates: Iterable[GateLike | Mapping[str, Any]]) -> None:
        items = tuple(gates)
        if not items:
            raise EmptyGateSet(
                "a GateSet needs at least one gate: a decision evaluated against no "
                "gates has not passed them, it has not been made. Use GateSet.of() if "
                "the caller may legitimately have none."
            )
        self._gates = items

    @classmethod
    def of(cls, gates: Iterable[GateLike | Mapping[str, Any]] | None) -> GateSet | None:
        items = tuple(gates or ())
        return cls(items) if items else None

    @property
    def passed(self) -> bool:
        return all(_passed(gate) for gate in self._gates)

    @property
    def blocking_failures(self) -> list[str]:
        return [_gate_id(gate) for gate in self._gates if _blocking(gate) and not _passed(gate)]

    def as_dicts(self) -> list[dict[str, Any]]:
        return [
            dict(gate)
            if isinstance(gate, Mapping)
            else (gate.as_dict() if hasattr(gate, "as_dict") else {"gate_id": _gate_id(gate)})
            for gate in self._gates
        ]

    def __iter__(self):
        return iter(self._gates)

    def __len__(self) -> int:
        return len(self._gates)

    def __bool__(self) -> bool:
        return True


def all_passed(gates: Iterable[GateLike | Mapping[str, Any]] | None) -> bool:
    gate_set = GateSet.of(gates)
    return gate_set is not None and gate_set.passed


def blocking_failures(gates: Iterable[GateLike | Mapping[str, Any]] | None) -> list[str]:
    gate_set = GateSet.of(gates)
    return gate_set.blocking_failures if gate_set is not None else []
