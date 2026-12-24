from __future__ import annotations

import random

from pheasant.graph.enrichment import PathIndex, _ArtifactRef, _match_suffix, _norm_rel
from pheasant.graph.simple import SimpleMultiDiGraph


def _linear(candidate, by_path):
    candidate = _norm_rel(candidate)
    if by_path.get(candidate):
        return by_path[candidate]
    found = [r for path, refs in by_path.items() if path.endswith("/" + candidate) for r in refs]
    return sorted(found, key=lambda ref: (ref.source_id, ref.relative_path, ref.node_id))


def test_indexed_path_lookup_finds_exactly_what_a_scan_finds():
    rnd = random.Random(3)
    names = ["a", "b", "c", "index.md", "api.md", "x.py"]
    index = PathIndex()
    for number in range(400):
        path = "/".join(rnd.choice(names) for _ in range(rnd.randint(1, 5)))
        index.setdefault(path, []).append(_ArtifactRef(f"n{number}", rnd.choice("st"), path))
    candidates = ["/".join(rnd.choice(names) for _ in range(rnd.randint(1, 4))) for _ in range(600)]
    hits = 0
    for candidate in [*candidates, "", "missing.md", "dex.md", "b/index.md"]:
        assert _match_suffix(candidate, index) == _linear(candidate, index), candidate
        assert _match_suffix(candidate, dict(index)) == _linear(candidate, index)
        hits += bool(_linear(candidate, index))
    assert hits > 100


class _NoScan(dict):
    def __iter__(self):
        raise AssertionError("scanned every edge")

    keys = values = items = __iter__


def _random_graph(seed):
    rnd = random.Random(seed)
    graph = SimpleMultiDiGraph()
    ids = [f"n{i}" for i in range(40)]
    for node in ids:
        graph.add_node(node, type="t", source_id="s")
    for _ in range(200):
        graph.add_edge(rnd.choice(ids), rnd.choice(ids), type="x")
    return rnd, graph, ids


def test_removing_nodes_leaves_exactly_the_untouched_edges():
    for seed in range(20):
        rnd, graph, ids = _random_graph(seed)
        for _ in range(4):
            gone = set(rnd.sample(ids, 5))
            expected = {p: dict(e) for p, e in graph._edges.items() if not gone & set(p)}
            graph.remove_nodes_from(gone)
            assert dict(graph._edges) == expected
            assert graph.number_of_edges() == sum(map(len, expected.values()))
            assert {(a, b) for a, held in graph._out.items() for b in held} == set(expected)
            assert {(a, b) for b, held in graph._in.items() for a in held} == set(expected)
            graph.add_node(ids[0], type="t", source_id="s")
            graph.add_edge(ids[0], ids[1], type="x")
            graph.remove_edges_where(ids[0], ids[1], lambda attrs, rnd=rnd: rnd.random() < 0.5)


def test_an_edit_never_scans_every_edge():
    _, graph, ids = _random_graph(1)
    graph.clear_graph_delta(graph.graph_delta())
    graph._edges = _NoScan(graph._edges)
    graph.remove_nodes_from(ids[:3])
    delta = graph.graph_delta("s")
    assert set(delta["node_removals"]) == set(ids[:3])
