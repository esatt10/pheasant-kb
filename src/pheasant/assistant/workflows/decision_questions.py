from __future__ import annotations

import re

MISS_KINDS: dict[str, str] = {
    "none": "Nothing the question needs is missing.",
    "content": "The passages are about the right thing but lack the specific facts, steps "
    "or examples the answer needs.",
    "location": "The passages are the right kind of file from the wrong package, directory "
    "or component.",
    "kind": "The passages are the wrong kind of file: documentation where source code or a "
    "usage example is needed, or tests instead of the implementation.",
    "absent": "Nothing in the passages bears on the question; the knowledge base may not cover it.",
}
UNCLEAR = "Below the sufficiency threshold, with no specific gap named."

PREMISE = (
    " A correction of a mistaken premise is sufficient only when direct evidence "
    "settles the question within the requested scope and time. Do not infer absence "
    "from silence or a reversed relationship. Check every requested part and flag "
    "material disagreements that the passages cannot resolve."
)
SUFFICIENCY = (
    "Taken together, do the passages contain enough evidence to answer the question "
    "correctly and specifically? Judge the substance, not the wording, and use the file "
    "metadata: a result set from the wrong place or of the wrong kind is not enough even "
    "when each passage reads plausibly." + PREMISE
)
CRITERIA = {
    "knowledge": " This is a knowledge-summary question: enough means one could say what the "
    "thing is, what its main parts are and what each is for. Exhaustive coverage is not "
    "required.",
    "procedural": " This is a procedural question: enough means a followable sequence AND at "
    "least one real example with the actual identifiers, arguments or config keys. Naming the "
    "right file, or describing a capability in prose, is not enough.",
}
SUFFICIENCY_COMPOSE = (
    "The question asks for a NEW artifact assembled from parts, so no passage is expected to "
    "contain the finished artifact and its absence is not a gap. For each component the "
    "question names, is there a passage documenting it — its actual type or API and its "
    "arguments? Say yes when every named component is documented, even though no passage "
    "shows them combined; say no when a named component has no such passage."
)

GROUNDED = (
    "Is the ANSWER supported by the passages it cites with [n] markers? Say no if it states "
    "something a cited passage contradicts, attributes a claim to a passage that does not "
    "support it, or makes a substantive factual claim that none of the passages supports. "
    "Summaries, paraphrases and connecting sentences that follow from the passages count as "
    "supported, and saying that evidence is missing is not a claim."
)
GROUNDED_COMPOSE = (
    " This ANSWER is a new artifact assembled from documented parts, so no passage contains it "
    "whole. Count as supported: connecting documented components by reference, names and "
    "placeholder values the author chose, and variables standing for values the reader must "
    "supply. Say no only if it uses a type, block, argument, attribute or API that the "
    "passages do not document, or uses one in a way a passage contradicts."
)
CITED = (
    "Read passage [{index}] on its own, ignoring every other passage. Does passage [{index}] "
    "state what the ANSWER attributes to [{index}]?"
)
RESPONSIVE = (
    "Does the ANSWER respond to the QUESTION that was asked? An answer that says plainly what "
    "the knowledge base does not cover counts as responding."
)
SETTLED = (
    "Does the ANSWER address the core of the QUESTION from the passages? Say yes if it "
    "covers the requested main comparison or explanation, or corrects a mistaken premise "
    "using the passages, even if it clearly caveats unavailable optional precision. Say no "
    "if a requested essential facet is missing, if it only describes what is unknown, "
    "or if it refuses to answer."
)

_STOPWORDS = frozenset(
    "a an and are as at be by can could do does for from how i in is it its me of on or "
    "should show tell that the their there these this to use using was what when where which "
    "who why will with would you your about into does explain describe".split()
)


def followup_candidates(
    question: str, intent: str, passages: list, shapes: dict, searched: list[str]
) -> list[str]:
    from pheasant.assistant.workflows.agentic import _dedupe, _query_key

    terms = [
        word
        for word in re.findall(r"[A-Za-z_][A-Za-z0-9_.\-]*", question)
        if word.lower() not in _STOPWORDS and len(word) > 2
    ]
    base = " ".join(dict.fromkeys(terms))[:80].strip()
    if not base:
        return []
    short = " ".join(list(dict.fromkeys(terms))[:3])
    candidates: list[str] = []
    directories: list[str] = []
    for passage in passages[:8]:
        path = str(passage.relative_path or "")
        if "/" in path:
            directory = path.rsplit("/", 1)[0]
            if directory not in directories:
                directories.append(directory)
    candidates += [f"{directory} {short}" for directory in directories[:3]]
    lowered = question.lower()
    symbols: list[str] = []
    for meta in shapes.values():
        for symbol in meta.get("symbols") or []:
            if symbol.lower() not in lowered and symbol not in symbols:
                symbols.append(str(symbol))
    wants_examples = intent in ("procedural", "compose")
    suffix = "example usage" if wants_examples else ""
    candidates += [f"{symbol} {suffix}".strip() for symbol in symbols[:3]]
    if wants_examples:
        candidates.append(f"{base} example configuration")
    else:
        candidates.append(f"{base} overview")
    done = {_query_key(query) for query in searched}
    offered: list[str] = []
    for query in _dedupe(candidates):
        query = without_secrets(query)
        if query and _query_key(query) not in done and query not in offered:
            offered.append(query)
    return offered[:6]


def without_secrets(query: str) -> str:
    from pheasant.security import egress

    return egress.check(query, destination="decisions", public=False).query
