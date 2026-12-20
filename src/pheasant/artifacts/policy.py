from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

STEERING_KINDS = ("alias", "preference", "exclusion")

VALID_MODES = ("auto", "off", "only", "prefer")
DEFAULT_MODE = "auto"

PREFER_SHARE = 0.5


@dataclass(frozen=True)
class ArtifactPolicy:
    mode: str = DEFAULT_MODE
    scopes: tuple[str, ...] | None = None
    subject: str | None = None
    current_only: bool = True
    as_of: str | None = None
    max_results: int | None = None
    include_rules: bool = False
    tiers: tuple[str, ...] | None = None

    @property
    def is_default(self) -> bool:
        return (
            self.mode == DEFAULT_MODE
            and not self.scopes
            and not self.subject
            and self.as_of is None
            and self.max_results is None
            and self.tiers is None
        )

    @classmethod
    def parse(cls, value: str | Mapping[str, Any] | MemoryPolicy | None) -> MemoryPolicy:
        if value is None:
            return cls()
        if isinstance(value, MemoryPolicy):
            return value
        if isinstance(value, str):
            mode = value.strip().lower()
            return cls(mode=mode if mode in VALID_MODES else DEFAULT_MODE)
        if not isinstance(value, Mapping):
            return cls()

        mode = str(value.get("mode") or DEFAULT_MODE).strip().lower()
        raw_scopes = value.get("scopes")
        if isinstance(raw_scopes, str):
            raw_scopes = [raw_scopes]
        scopes = tuple(str(scope) for scope in raw_scopes) if raw_scopes else None
        raw_tiers = value.get("tiers")
        if isinstance(raw_tiers, str):
            raw_tiers = [raw_tiers]
        tiers = tuple(str(tier) for tier in raw_tiers) if raw_tiers else None
        max_results = value.get("max_results")
        return cls(
            mode=mode if mode in VALID_MODES else DEFAULT_MODE,
            scopes=scopes,
            subject=(str(value["subject"]) if value.get("subject") else None),
            current_only=bool(value.get("current_only", True)),
            as_of=(str(value["as_of"]) if value.get("as_of") else None),
            max_results=(int(max_results) if max_results is not None else None),
            include_rules=bool(value.get("include_rules", False)),
            tiers=tiers,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "scopes": list(self.scopes) if self.scopes else None,
            "subject": self.subject,
            "current_only": self.current_only,
            "as_of": self.as_of,
            "max_results": self.max_results,
            "include_rules": self.include_rules,
            "tiers": list(self.tiers) if self.tiers else None,
        }


def utc_now_iso() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


ALL_TIERS = ("hot", "cold")
DEFAULT_TIERS = ("hot",)


def allowed_tiers(policy: MemoryPolicy) -> tuple[str, ...]:
    if policy.tiers:
        return tuple(policy.tiers)
    if policy.as_of or not policy.current_only:
        return ALL_TIERS
    return DEFAULT_TIERS


def validity_instant(policy: MemoryPolicy, now: str) -> str | None:
    if policy.as_of:
        return policy.as_of
    return now if policy.current_only else None


@dataclass(frozen=True)
class Clause:
    name: str
    sql: Callable[[str], tuple[str, list[Any]]]
    holds: Callable[[Mapping[str, Any]], bool]


def clauses(policy: MemoryPolicy, *, now: str) -> list[Clause]:
    built: list[Clause] = []

    if not policy.include_rules:
        steering_placeholders = ",".join("?" for _ in STEERING_KINDS)
        built.append(
            Clause(
                name="steering",
                sql=lambda alias: (
                    f"COALESCE({alias}.kind, '') NOT IN ({steering_placeholders})",
                    list(STEERING_KINDS),
                ),
                holds=lambda record: str(record.get("kind") or "") not in STEERING_KINDS,
            )
        )

    tiers = allowed_tiers(policy)
    tier_placeholders = ",".join("?" for _ in tiers)
    built.append(
        Clause(
            name="tier",
            sql=lambda alias: (
                f"COALESCE(NULLIF({alias}.tier, ''), 'hot') IN ({tier_placeholders})",
                list(tiers),
            ),
            holds=lambda record: str(record.get("tier") or "hot") in tiers,
        )
    )

    if policy.scopes:
        scopes = tuple(policy.scopes)
        scope_placeholders = ",".join("?" for _ in scopes)
        built.append(
            Clause(
                name="scope",
                sql=lambda alias: (f"{alias}.scope IN ({scope_placeholders})", list(scopes)),
                holds=lambda record: str(record.get("scope") or "") in scopes,
            )
        )

    needle = (policy.subject or "").strip().lower()
    if needle:
        built.append(
            Clause(
                name="subject",
                sql=lambda alias: (
                    f"LOWER(COALESCE({alias}.subject, '')) LIKE ?",
                    [f"%{needle}%"],
                ),
                holds=lambda record: needle in str(record.get("subject") or "").lower(),
            )
        )

    instant = validity_instant(policy, now)
    if instant is not None:
        built.append(
            Clause(
                name="valid_from",
                sql=lambda alias: (
                    f"(COALESCE({alias}.valid_from, '') = '' OR {alias}.valid_from <= ?)",
                    [instant],
                ),
                holds=lambda record: (
                    not (
                        str(record.get("valid_from") or "")
                        and str(record.get("valid_from") or "") > instant
                    )
                ),
            )
        )
        built.append(
            Clause(
                name="valid_until",
                sql=lambda alias: (
                    f"(COALESCE({alias}.valid_until, '') = '' OR {alias}.valid_until > ?)",
                    [instant],
                ),
                holds=lambda record: (
                    not (
                        str(record.get("valid_until") or "")
                        and str(record.get("valid_until") or "") <= instant
                    )
                ),
            )
        )

    return built


def admits(policy: MemoryPolicy, record: Mapping[str, Any] | None, *, now: str) -> bool:
    if record is None:
        return policy.mode != "only"
    if policy.mode == "off":
        return False
    return all(clause.holds(record) for clause in clauses(policy, now=now))


def unique_records(index: Mapping[str, Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    seen: set[str] = set()
    out: list[Mapping[str, Any]] = []
    for record in index.values():
        key = str(record.get("record_id") or "")
        if key in seen:
            continue
        seen.add(key)
        out.append(record)
    return out


def may_filter(policy: MemoryPolicy, index: Mapping[str, Mapping[str, Any]], *, now: str) -> bool:
    if not index:
        return False
    if not policy.is_default:
        return True
    return any(not admits(policy, record, now=now) for record in unique_records(index))


def sql_predicate(
    policy: MemoryPolicy, *, now: str, alias: str = "memory_records"
) -> tuple[str, list[Any]]:
    if policy.mode == "off":
        return f"{alias}.record_id IS NULL", []

    fragments: list[str] = []
    params: list[Any] = []
    for clause in clauses(policy, now=now):
        fragment, clause_params = clause.sql(alias)
        fragments.append(fragment)
        params.extend(clause_params)

    qualifies = " AND ".join(fragments) if fragments else "1=1"
    if policy.mode == "only":
        return f"({alias}.record_id IS NOT NULL AND {qualifies})", params
    return f"({alias}.record_id IS NULL OR ({qualifies}))", params


INDEX_COLUMNS = (
    "artifact_id, source_id, record_id, scope, subject, kind, asserted_at, valid_from, "
    "valid_until, tier"
)


_PATH_KEY = "\x00"


def load_memory_index(state: Any) -> dict[str, dict[str, Any]]:
    if state is None:
        return {}
    try:
        rows = state.rows(f"SELECT {INDEX_COLUMNS} FROM memory_records")
    except Exception:  # pragma: no cover - a state store older than 33.5
        return {}
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        record = dict(row)
        artifact_id = str(record.get("artifact_id") or "")
        index[artifact_id] = record
        relative_path = relative_path_of(artifact_id)
        source_id = record.get("source_id") or ""
        if relative_path:
            index[f"{source_id}{_PATH_KEY}{relative_path}"] = record
    return index


def relative_path_of(stable_id: str) -> str:
    parts = stable_id.split(":", 2)
    if len(parts) < 3:
        return ""
    tail = parts[2]
    for marker in (":sha256=", ":branch="):
        if marker in tail:
            return tail.rsplit(marker, 1)[0]
    return tail


def resolve(item: Mapping[str, Any], index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if not index:
        return None
    node_id = str(item.get("node_id") or "")
    record = index.get(node_id)
    if record is not None:
        return record
    derived_from = item.get("artifact_id")
    if derived_from:
        record = index.get(str(derived_from))
        if record is not None:
            return record
    for endpoint in ("target", "source"):
        value = item.get(endpoint)
        if value:
            record = index.get(str(value))
            if record is not None:
                return record
    provenance = item.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    source_id = item.get("source_id") or provenance.get("source_id") or ""
    relative_path = (
        item.get("relative_path") or provenance.get("relative_path") or relative_path_of(node_id)
    )
    if source_id and relative_path:
        return index.get(f"{source_id}{_PATH_KEY}{relative_path}")
    return None


def describe(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "record_id": record.get("record_id"),
        "scope": record.get("scope"),
        "subject": record.get("subject"),
        "kind": record.get("kind"),
        "asserted_at": record.get("asserted_at"),
        "tier": str(record.get("tier") or "hot"),
    }


MemoryPolicy = ArtifactPolicy
