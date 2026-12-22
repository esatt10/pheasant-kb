from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import workspace_scope  # noqa: E402
from tests.test_private_visibility import KB, region  # noqa: E402, F401

PRIVATE = f"file:{KB}~notes:plan.md:branch=none"
SHARED = "file:docs:guide.md:branch=none"


class _Vectors:
    def search(self, query: str, **_: Any) -> list[dict[str, Any]]:
        return [
            {
                "id": f"{artifact}#chunk=0",
                "chunk_id": f"{artifact}#chunk=0",
                "type": "chunk",
                "artifact_id": artifact,
                "source_id": source,
                "relative_path": path,
                "score": 0.9,
                "text": text,
            }
            for artifact, source, path, text in (
                (PRIVATE, f"{KB}~notes", "plan.md", "zeppelin launch"),
                (SHARED, "docs", "guide.md", "gateway credentials"),
            )
        ]


def _paths(searcher: Any, kb: str) -> set[str]:
    answer = searcher.search_context(kb, "zeppelin", mode="vector", max_results=10)
    return {str(hit.get("relative_path") or "") for hit in answer["results"]}


def test_vector_arm_hits_leave_only_under_the_callers_policy(
    region: dict[str, Any],  # noqa: F811
) -> None:
    searcher = region["tools"].searcher
    searcher.vector = _Vectors()
    kb = region["tools"].config.knowledge_base_id
    with workspace_scope.as_principal("eve@example.com"):
        assert _paths(searcher, kb) == {"guide.md"}
    with workspace_scope.as_principal("op@host.example"):
        assert _paths(searcher, kb) == {"guide.md"}
    with workspace_scope.as_principal(""):
        assert _paths(searcher, kb) == {"guide.md"}
    with workspace_scope.as_principal("dana@example.com"):
        assert _paths(searcher, kb) == {"plan.md", "guide.md"}


def test_the_resident_matrix_path_is_readmitted_the_same_way(
    region: dict[str, Any],  # noqa: F811
) -> None:
    from pheasant.persistence.visibility import admit

    hits = _Vectors().search("zeppelin")
    with workspace_scope.as_principal("eve@example.com"):
        assert [h["source_id"] for h in admit(region["state"], hits)] == ["docs"]
