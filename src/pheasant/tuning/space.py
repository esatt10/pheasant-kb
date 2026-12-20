from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pheasant.evaluation.contracts import digest
from pheasant.search.ranking import BOUNDS, PARAMETER_STAGES, RankingParameters, clamp

REFUSION = "refusion"
REQUERY = "requery"


@dataclass(frozen=True)
class Parameter:
    name: str
    stage: str
    cost_class: str
    candidates: tuple[float, ...]
    rationale: str

    def neighbours(self, current: float) -> list[float]:
        ordered = sorted(self.candidates, key=lambda value: (abs(value - current), value))
        return [value for value in ordered if value != current]

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "stage": self.stage,
            "cost_class": self.cost_class,
            "candidates": list(self.candidates),
            "bounds": list(BOUNDS.get(self.name, ())),
            "rationale": self.rationale,
        }


DEFAULT_PARAMETERS: tuple[Parameter, ...] = (
    Parameter(
        name="rrf_k",
        stage="fusion",
        cost_class=REFUSION,
        candidates=(10.0, 20.0, 30.0, 60.0, 90.0, 120.0, 200.0),
        rationale=(
            "How hard fusion damps the top ranks. Low k lets one arm's confident "
            "first place decide the merge; high k makes agreement between arms "
            "the dominant signal. 60 is the RRF paper's value and a default, not "
            "a measurement of this corpus."
        ),
    ),
    Parameter(
        name="text_arm_weight",
        stage="fusion",
        cost_class=REFUSION,
        candidates=(0.5, 0.75, 1.0, 1.5, 2.0, 3.0),
        rationale=(
            "What the lexical arm's ordering is worth in the merge. Worth moving "
            "when the diagnosis shows the text arm holding targets that fusion "
            "ranks below vector or graph hits."
        ),
    ),
    Parameter(
        name="vector_arm_weight",
        stage="fusion",
        cost_class=REFUSION,
        candidates=(0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0),
        rationale=(
            "Includes 0.0 deliberately: a stale or badly-dimensioned vector index "
            "actively costs ranking, and proving that the merge is better without "
            "it is a legitimate and useful outcome."
        ),
    ),
    Parameter(
        name="graph_arm_weight",
        stage="fusion",
        cost_class=REFUSION,
        candidates=(0.0, 0.25, 0.5, 0.75, 1.0, 1.5),
        rationale=(
            "The graph arm returns symbols and entities, which are the right "
            "answer to some queries and noise in others; the balance is a "
            "property of the corpus, not of the software."
        ),
    ),
    Parameter(
        name="title_weight",
        stage="lexical_candidates",
        cost_class=REQUERY,
        candidates=(2.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0),
        rationale=(
            "`title` is the file's basename. It is 8 because untuned a filename "
            "match was worth one body word and BM25 then ranked by body brevity; "
            "how far above `text` it should sit depends on whether the corpus is "
            "code (filenames are meaningful) or prose (they are not)."
        ),
    ),
    Parameter(
        name="path_weight",
        stage="lexical_candidates",
        cost_class=REQUERY,
        candidates=(1.0, 2.0, 3.0, 4.0, 6.0, 8.0),
        rationale="How much the full relative path contributes next to the basename.",
    ),
    Parameter(
        name="heading_weight",
        stage="lexical_candidates",
        cost_class=REQUERY,
        candidates=(0.0, 1.0, 2.0, 3.0, 4.0, 6.0),
        rationale=(
            "Worth nothing on a corpus with no extracted taxonomy and worth a "
            "great deal on one where chunks are cut at section boundaries, which "
            "is exactly the kind of thing a region should measure rather than "
            "inherit."
        ),
    ),
    Parameter(
        name="text_weight",
        stage="lexical_candidates",
        cost_class=REQUERY,
        candidates=(0.5, 1.0, 1.5, 2.0, 3.0),
        rationale=(
            "The body. Moving this is equivalent to moving the other three the "
            "other way, so it is on the ladder mostly to let a descent express "
            "'the fields are too far apart' in one step instead of three."
        ),
    ),
    Parameter(
        name="depth_prior",
        stage="structural_prior",
        cost_class=REQUERY,
        candidates=(0.0, 0.025, 0.05, 0.1, 0.15, 0.25),
        rationale=(
            "Tie-breaks toward files nearer the root, which is the only signal "
            "separating 412 identically-named READMEs. Too high and it buries "
            "legitimately deep code; 0.0 turns it off, which is the right answer "
            "for a flat corpus."
        ),
    ),
    Parameter(
        name="test_prior",
        stage="structural_prior",
        cost_class=REQUERY,
        candidates=(0.0, 0.3, 0.6, 1.0, 1.5, 2.0),
        rationale=(
            "Pushes test files below implementations for 'where is X implemented'. "
            "A region whose users mostly ask about tests wants this near zero, and "
            "there is no way to know which kind of region this is without asking "
            "the queries."
        ),
    ),
    Parameter(
        name="sample_prior",
        stage="structural_prior",
        cost_class=REQUERY,
        candidates=(0.0, 0.15, 0.3, 0.6, 1.0),
        rationale="The same, one notch softer: sample code is often a legitimate answer.",
    ),
    Parameter(
        name="filter_overfetch",
        stage="filters",
        cost_class=REQUERY,
        candidates=(1.0, 2.0, 3.0, 4.0, 6.0),
        rationale=(
            "How far past `max_results` the arms fetch when a post-filter will "
            "remove candidates afterwards — ACL, memory policy, section, and the "
            "retrieval criteria a caller passes (`exclude_sources`, `node_types`, "
            "`min_score`, `source_types`). Under-fetching here shows up as a "
            "`filters` miss that no amount of ranking fixes: the document was "
            "never in the window the filter ran over."
        ),
    ),
)


@dataclass(frozen=True)
class ParameterSpace:
    parameters: tuple[Parameter, ...] = DEFAULT_PARAMETERS
    pinned: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "parameters",
            tuple(p for p in self.parameters if p.name not in self.pinned),
        )

    @property
    def digest(self) -> str:
        return digest(
            [(p.name, p.stage, p.cost_class, list(p.candidates)) for p in self.parameters],
            sorted(self.pinned),
        )

    def by_name(self, name: str) -> Parameter | None:
        return next((p for p in self.parameters if p.name == name), None)

    def for_stage(self, stage: str) -> list[Parameter]:
        wanted = {stage}
        if stage == "truncation":
            wanted.add("fusion")
        if stage == "lexical_candidates":
            wanted.add("structural_prior")
        return [p for p in self.parameters if p.stage in wanted]

    def cost_classes(self) -> dict[str, list[str]]:
        classes: dict[str, list[str]] = {REFUSION: [], REQUERY: []}
        for parameter in self.parameters:
            classes.setdefault(parameter.cost_class, []).append(parameter.name)
        return classes

    def as_dict(self) -> dict[str, Any]:
        return {
            "digest": self.digest,
            "pinned": sorted(self.pinned),
            "parameters": [p.as_dict() for p in self.parameters],
            "cost_classes": self.cost_classes(),
        }


def baseline_values(ranking: RankingParameters, space: ParameterSpace) -> dict[str, float]:
    values = ranking.values()
    return {p.name: clamp(p.name, values[p.name]) for p in space.parameters if p.name in values}


def apply_point(ranking: RankingParameters, values: dict[str, float]) -> RankingParameters:
    return ranking.with_overlay(values, provenance="trial")


def validate_space(space: ParameterSpace) -> list[str]:
    problems: list[str] = []
    for parameter in space.parameters:
        if parameter.name not in PARAMETER_STAGES:
            problems.append(f"{parameter.name}: not a ranking parameter")
            continue
        declared = PARAMETER_STAGES[parameter.name]
        if declared != parameter.stage:
            problems.append(
                f"{parameter.name}: space says stage {parameter.stage!r}, ranking says {declared!r}"
            )
        if parameter.cost_class not in (REFUSION, REQUERY):
            problems.append(f"{parameter.name}: unknown cost class {parameter.cost_class!r}")
        if parameter.stage == "fusion" and parameter.cost_class != REFUSION:
            problems.append(f"{parameter.name}: a fusion parameter is always re-fusable")
        if parameter.stage != "fusion" and parameter.cost_class == REFUSION:
            problems.append(
                f"{parameter.name}: acts on {parameter.stage!r}, which changes the "
                "candidates, so it cannot be evaluated by re-fusion"
            )
        low, high = BOUNDS.get(parameter.name, (float("-inf"), float("inf")))
        outside = [value for value in parameter.candidates if not low <= value <= high]
        if outside:
            problems.append(f"{parameter.name}: candidates outside bounds: {outside}")
        if not parameter.candidates:
            problems.append(f"{parameter.name}: empty ladder")
    return problems
