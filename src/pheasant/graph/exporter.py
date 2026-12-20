from __future__ import annotations

from pheasant.graph.simple import SimpleMultiDiGraph


def node_link(
    graph: SimpleMultiDiGraph,
    node_limit: int | None = None,
    link_limit: int | None = None,
    node_types: set[str] | None = None,
    exclude_node_types: set[str] | None = None,
    source_id: str | None = None,
    source_ids: list[str] | None = None,
    exclude_source_ids: list[str] | None = None,
) -> dict:
    remote = getattr(graph, "remote_node_link", None)
    if callable(remote):
        return remote(
            node_limit=node_limit,
            link_limit=link_limit,
            node_types=sorted(node_types) if node_types else None,
            exclude_node_types=sorted(exclude_node_types) if exclude_node_types else None,
            source_id=source_id,
            **({"source_ids": list(source_ids)} if source_ids is not None else {}),
            **({"exclude_source_ids": list(exclude_source_ids)} if exclude_source_ids else {}),
        )

    included = set(source_ids) if source_ids is not None else None
    excluded = set(exclude_source_ids or [])
    filtering = bool(
        node_types or exclude_node_types or source_id or included is not None or excluded
    )

    def keep(node: dict) -> bool:
        if node_types and node.get("type") not in node_types:
            return False
        if exclude_node_types and node.get("type") in exclude_node_types:
            return False
        if source_id and node.get("source_id") not in (source_id, None):
            return False
        if included is not None and node.get("source_id") not in included:
            return False
        if excluded and node.get("source_id") in excluded:
            return False
        return True

    with graph.reading():
        if node_limit is None and link_limit is None and not filtering:
            payload = graph.to_node_link()
            payload.update(
                {
                    "total_nodes": graph.number_of_nodes(),
                    "total_links": graph.number_of_edges(),
                    "truncated": False,
                }
            )
            return payload

        total_nodes = graph.number_of_nodes()
        total_links = graph.number_of_edges()
        max_nodes = total_nodes if node_limit is None else max(0, node_limit)
        max_links = total_links if link_limit is None else max(0, link_limit)

        nodes = []
        selected_ids: set[str] = set()
        eligible = 0
        for node_id, attrs in graph.iter_nodes():
            if not keep(attrs):
                continue
            eligible += 1
            if len(nodes) >= max_nodes:
                continue
            nodes.append(dict(attrs))
            selected_ids.add(node_id)

        links = []
        for (source, target), edge_map in graph.iter_edges():
            if source not in selected_ids or target not in selected_ids:
                continue
            for key, data in edge_map.items():
                if len(links) >= max_links:
                    break
                links.append({"source": source, "target": target, "key": key, **data})
            if len(links) >= max_links:
                break

    return {
        "directed": True,
        "multigraph": True,
        "graph": {},
        "nodes": nodes,
        "links": links,
        "total_nodes": total_nodes,
        "total_links": total_links,
        "matched_nodes": eligible,
        "filtered": filtering,
        "truncated": len(nodes) < eligible,
    }


def cytoscape(graph: SimpleMultiDiGraph) -> dict:
    remote = getattr(graph, "remote_cytoscape", None)
    if callable(remote):
        return remote()
    payload = graph.to_node_link()
    elements = {"nodes": [{"data": data} for data in payload["nodes"]], "edges": []}
    for edge in payload["links"]:
        elements["edges"].append({"data": edge})
    return {"elements": elements}
