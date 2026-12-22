import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.services.fluid import Fluid, _taxonomy_paths


def test_live_selectors_follow_changes_and_preserve_authorization():
    state = StateStore()
    docs = [
        dict(id="a", source="repo", path="docs/a.md", sha256="1"),
        dict(id="b", source="repo", path="docs/private/b.md", sha256="2"),
        dict(id="c", source="repo", path="docs-old/c.md", sha256="3"),
    ]
    allowed = {"kb"}
    topics = {
        ("repo", "docs/a.md"): [["Team", "Delivery"]],
        ("repo", "docs/private/b.md"): [["Team", "Private"]],
    }
    fluid = Fluid(
        state, lambda a, k: k in allowed, lambda a, k: docs, taxonomy=lambda a, k, ds: topics
    )
    leaf = {"type": "leaf", "kb": "kb"}
    folder = {"type": "folder", "input": leaf, "source": "repo", "folder": "docs"}
    excluded = {"type": "folder", "input": leaf, "source": "repo", "folder": "docs/private"}
    selected = {
        "type": "rules",
        "rules": [
            {"include": True, "selector": folder},
            {"include": False, "selector": excluded},
        ],
    }
    topic = {"type": "taxonomy", "input": leaf, "path": ["Team", "Delivery"]}
    try:
        plan = fluid.plan(
            "alice", {"folder": selected, "topic": topic}, {"folder": 0, "topic": 0}, "create"
        )
        preview = fluid.preview("alice", plan)
        assert [d["id"] for d in preview["documents"]["folder"]] == ["a"]
        assert [d["id"] for d in preview["documents"]["topic"]] == ["a"]
        fluid.apply("alice", plan, preview["token"])
        docs.extend(
            [
                dict(id="d", source="repo", path="docs/nested/d.md", sha256="4"),
                dict(id="e", source="repo", path="docs/private/e.md", sha256="5"),
                dict(id="f", source="other", path="other/f.md", sha256="6"),
            ]
        )
        topics[("repo", "docs/nested/d.md")] = [["Team", "Delivery", "New"]]
        topics[("other", "other/f.md")] = [["Team", "Delivery"]]
        assert {d["id"] for d in fluid.explain("alice", "folder")["documents"]["folder"]} == {
            "a",
            "d",
        }
        assert {d["id"] for d in fluid.explain("alice", "topic")["documents"]["topic"]} == {
            "a",
            "d",
            "f",
        }
        change = fluid.plan("alice", {"new": folder}, {"new": 0}, "stale")
        token = fluid.preview("alice", change)["token"]
        docs.append(dict(id="g", source="repo", path="docs/g.md", sha256="7"))
        with pytest.raises(ValueError, match="stale preview"):
            fluid.apply("alice", change, token)
        allowed.clear()
        with pytest.raises(ValueError, match="origin unavailable"):
            fluid.explain("alice", "folder")
    finally:
        state.close()


def test_source_exact_fallback_and_validation():
    service = object.__new__(Fluid)
    service.authorize_kb = lambda actor, kb: True
    docs = [
        dict(id="a", source="s", path="dir/a.md", sha256="x"),
        dict(id="b", source="s", path="dir/b.md", sha256="y"),
    ]
    reads = []
    service.documents = lambda actor, kb: reads.append(kb) or docs
    leaf = {"type": "leaf", "kb": "kb"}
    source = {"type": "source", "input": leaf, "source": "s"}
    taxonomy = {"type": "taxonomy", "input": leaf, "path": ["s", "dir"]}
    exact = {"type": "files", "input": leaf, "files": [dict(id="a", source="s", path="dir/a.md")]}
    result = service._resolve("a", {}, {"source": source, "topic": taxonomy, "exact": exact}, None)
    assert [len(result["documents"][k]) for k in ("source", "topic", "exact")] == [2, 2, 1]
    assert reads == ["kb"]
    folder = {"type": "folder", "input": leaf, "source": "s", "folder": "dir"}
    ordered = {
        "type": "rules",
        "rules": [
            {"include": True, "selector": source},
            {"include": False, "selector": folder},
            {"include": True, "selector": exact},
        ],
    }
    assert [d["id"] for d in service._resolve("a", {}, {"x": ordered}, None)["documents"]["x"]] == [
        "a"
    ]
    with pytest.raises(ValueError, match="invalid selection rule"):
        service._resolve(
            "a", {}, {"x": {"type": "rules", "rules": [{"include": 1, "selector": leaf}]}}, None
        )
    with pytest.raises(ValueError, match="invalid taxonomy"):
        service._resolve("a", {}, {"x": {**taxonomy, "path": []}}, None)
    with pytest.raises(ValueError):
        service._resolve(
            "a", {}, {"x": {"type": "folder", "input": leaf, "source": "s", "folder": "../x"}}, None
        )


def test_remote_taxonomy_paths_and_truncation():
    class Graph:
        def remote_taxonomy(self, source, max_nodes):
            if source == "large":
                return {"truncated": True, "documents": []}
            return {
                "truncated": False,
                "documents": [
                    {
                        "relative_path": "a.md",
                        "tree": [
                            {"title": "Team", "children": [{"title": "Delivery", "children": []}]}
                        ],
                    }
                ],
            }

    paths = _taxonomy_paths(Graph(), [{"source": "one"}, {"source": "large"}])
    assert paths == {("one", "a.md"): [["Team", "Delivery"]]}


def test_resident_taxonomy_nests_headings_in_document_order():
    from contextlib import nullcontext

    class Graph:
        def reading(self):
            return nullcontext()

        def filtered_nodes(self, **kwargs):
            return [
                (
                    "child",
                    {
                        "type": "heading",
                        "source_id": "one",
                        "relative_path": "a.md",
                        "title": "Delivery",
                        "level": 2,
                        "start_line": 3,
                    },
                ),
                (
                    "root",
                    {
                        "type": "heading",
                        "source_id": "one",
                        "relative_path": "a.md",
                        "title": "Team",
                        "level": 1,
                        "start_line": 1,
                    },
                ),
            ]

    assert _taxonomy_paths(Graph(), [{"source": "one"}]) == {
        ("one", "a.md"): [["Team"], ["Team", "Delivery"]]
    }


def test_ordered_nested_rules_follow_future_descendants():
    service = object.__new__(Fluid)
    service.authorize_kb = lambda actor, kb: True
    docs = [
        dict(id="keep", source="s", path="docs/team/keep/a.md", sha256="1"),
        dict(id="omit", source="s", path="docs/team/other/a.md", sha256="2"),
    ]
    service.documents = lambda actor, kb: docs
    leaf = {"type": "leaf", "kb": "kb"}

    def folder(path):
        return {"type": "folder", "input": leaf, "source": "s", "folder": path}

    rules = {
        "type": "rules",
        "rules": [
            {"include": True, "selector": folder("docs")},
            {"include": False, "selector": folder("docs/team")},
            {"include": True, "selector": folder("docs/team/keep")},
        ],
    }

    def members():
        return {d["id"] for d in service._resolve("a", {}, {"x": rules}, None)["documents"]["x"]}

    assert members() == {"keep"}
    docs.extend(
        [
            dict(id="new-keep", source="s", path="docs/team/keep/sub/b.md", sha256="3"),
            dict(id="new-omit", source="s", path="docs/team/other/b.md", sha256="4"),
        ]
    )
    assert members() == {"keep", "new-keep"}


def test_ui_expression_exact_exclusion_and_taxonomy_reclassification():
    service = object.__new__(Fluid)
    service.authorize_kb = lambda actor, kb: True
    docs = [
        dict(id="a", source="s", path="a.md", sha256="1"),
        dict(id="b", source="s", path="b.md", sha256="2"),
    ]
    service.documents = lambda actor, kb: docs
    classifications = {("s", "a.md"): [["Team", "Delivery"]], ("s", "b.md"): [["Team", "Delivery"]]}
    service.taxonomy = lambda actor, kb, entries: classifications
    leaf = {"type": "leaf", "kb": "kb"}
    topic = {"type": "taxonomy", "input": leaf, "path": ["Team"]}
    exact = {"type": "files", "input": leaf, "files": [{"id": "b", "source": "s", "path": "b.md"}]}
    expr = {
        "type": "union",
        "items": [
            {"type": "empty"},
            {
                "type": "rules",
                "rules": [
                    {"include": True, "selector": topic},
                    {"include": False, "selector": exact},
                ],
            },
        ],
    }

    def members():
        return {d["id"] for d in service._resolve("a", {}, {"x": expr}, None)["documents"]["x"]}

    assert members() == {"a"}
    classifications[("s", "a.md")] = [["Other"]]
    assert members() == set()


def test_search_resolves_new_live_folder_documents():
    from pheasant.services.fluid_search import search
    from tests.conftest import seed_source

    state = StateStore()
    seed_source(state)
    docs = []
    service = Fluid(state, lambda actor, kb: True, lambda actor, kb: docs)
    leaf = {"type": "leaf", "kb": "demo"}
    folder = {"type": "folder", "input": leaf, "source": "demo", "folder": "docs"}
    try:
        plan = service.plan("alice", {"live": folder}, {"live": 0}, "live")
        service.apply("alice", plan, service.preview("alice", plan)["token"])
        for name, path in [("inside", "docs/nested/a.md"), ("outside", "docs-old/a.md")]:
            state.execute(
                "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) "
                "VALUES(?,?,?,?,?,?)",
                (name, "demo", "document", path, path, name),
            )
            state.execute(
                "INSERT INTO chunks_fts(chunk_id,source_id,artifact_id,text) VALUES(?,?,?,?)",
                (name, "demo", name, "quartzsignal"),
            )
            docs.append(dict(id=name, source="demo", path=path, sha256=name))
        result = search(service, "alice", "live", "quartzsignal", record_receipt=False)
        assert [row["artifact_id"] for row in result["results"]] == ["inside"]
    finally:
        state.close()
