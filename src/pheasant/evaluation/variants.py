from __future__ import annotations

from typing import Any

from pheasant.evaluation.contracts import Variant

STEERING_KINDS: tuple[str, ...] = ("alias", "preference", "exclusion")

CORPUS_BASELINE = "B0"


def default_matrix(*, candidate_ids: tuple[str, ...] = ()) -> list[Variant]:
    matrix = [
        Variant(
            variant_id="B0",
            label="corpus baseline",
            memory_results="off",
            steering_kinds=(),
            description="No memory passages and no steering rules. The reference point.",
        ),
        Variant(
            variant_id="B1",
            label="artifact knowledge",
            memory_results="auto",
            steering_kinds=(),
            baseline_variant_id=CORPUS_BASELINE,
            description="Memory records compete for slots as ordinary passages.",
        ),
        Variant(
            variant_id="B2",
            label="alias steering",
            memory_results="off",
            steering_kinds=("alias",),
            baseline_variant_id=CORPUS_BASELINE,
            description="Vocabulary adaptation only: query expansion from alias rules.",
        ),
        Variant(
            variant_id="B3",
            label="preference steering",
            memory_results="off",
            steering_kinds=("preference",),
            baseline_variant_id=CORPUS_BASELINE,
            description="Preferred-path ranking only.",
        ),
        Variant(
            variant_id="B4",
            label="exclusion steering",
            memory_results="off",
            steering_kinds=("exclusion",),
            baseline_variant_id=CORPUS_BASELINE,
            description="Noise suppression only.",
        ),
        Variant(
            variant_id="B5",
            label="artifact knowledge and steering",
            memory_results="auto",
            steering_kinds=STEERING_KINDS,
            baseline_variant_id=CORPUS_BASELINE,
            description="Everything the memory system currently does.",
        ),
    ]
    if candidate_ids:
        matrix.append(
            Variant(
                variant_id="B6",
                label="candidate shadow",
                memory_results="auto",
                steering_kinds=STEERING_KINDS,
                baseline_variant_id="B5",
                candidate_ids=tuple(sorted(candidate_ids)),
                description=(
                    "B5 plus the proposed interventions. Never a production "
                    "configuration; it exists to be compared with B5."
                ),
            )
        )
    return matrix


def leave_one_out(base: Variant, record_id: str) -> Variant:
    return Variant(
        variant_id=f"{base.variant_id}-loo-{record_id}",
        label=f"{base.label} without {record_id}",
        memory_results=base.memory_results,
        steering_kinds=base.steering_kinds,
        tiers=base.tiers,
        baseline_variant_id=base.variant_id,
        excluded_record_ids=(record_id,),
        description=f"{base.description} One record ({record_id}) held out.",
    )


def leave_one_cluster_out(base: Variant, cluster_id: str, record_ids: tuple[str, ...]) -> Variant:
    return Variant(
        variant_id=f"{base.variant_id}-loco-{cluster_id}",
        label=f"{base.label} without cluster {cluster_id}",
        memory_results=base.memory_results,
        steering_kinds=base.steering_kinds,
        tiers=base.tiers,
        baseline_variant_id=base.variant_id,
        excluded_record_ids=tuple(sorted(record_ids)),
        description=f"{base.description} Cluster {cluster_id} held out.",
    )


def tier_comparison(base: Variant) -> Variant:
    return Variant(
        variant_id=f"{base.variant_id}-cold",
        label=f"{base.label} + cold tier",
        memory_results=base.memory_results,
        steering_kinds=base.steering_kinds,
        tiers=("hot", "cold"),
        baseline_variant_id=base.variant_id,
        description=f"{base.description} Cold tier included.",
    )


def selected_matrix(settings: Any, *, candidate_ids: tuple[str, ...] = ()) -> list[Variant]:
    if settings is None:
        return default_matrix(candidate_ids=candidate_ids)
    wanted = {
        "B0": True,
        "B1": bool(getattr(settings, "memory_content", True)),
        "B2": bool(getattr(settings, "alias_only", True)),
        "B3": bool(getattr(settings, "preference_only", True)),
        "B4": bool(getattr(settings, "exclusion_only", True)),
        "B5": bool(getattr(settings, "full_memory", True)),
        "B6": bool(getattr(settings, "candidate_shadow", True)) and bool(candidate_ids),
    }
    return [
        v for v in default_matrix(candidate_ids=candidate_ids) if wanted.get(v.variant_id, True)
    ]
