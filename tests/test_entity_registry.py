"""The entity registry: one canonical entity over every way a corpus names it.

Five claims, each with a way to fail:

1. **The rules are deterministic and conservative.** Articles, CamelCase,
   case, a legal suffix and the number of a several-word name fold; a
   one-word plural and one word in capitals do not; strongest signal first
   (an extension's id, an email, a domain, the name); a seed alias two seeds
   share joins neither; and two keys never share a node id.
2. **They hold on labelled pairs**: at least 200, precision at least 95% and
   at least 60% of the true duplicates merged (the phase gate).
3. **The pass links mentions and leaves retrieval alone**: every mention gets
   one ``refers_to`` edge, mentions in two sources meet at one canonical node,
   and no search returns a canonical node.
4. **Incremental equals full, on both writers**: an edit that renames or drops
   a mention moves or removes its canonical entity exactly as a full sync of
   the edited tree would, and the row working set writes what the resident
   graph writes.
5. **A card is what the caller may read**: an entity mentioned only in a
   document the caller may not read is 404 (never 403), and a spelling that
   only such a document uses is not on the card. HTTP and MCP answer alike,
   refusal text included.
"""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.graph import entity_registry
from pheasant.graph.entity_registry import (
    Seeds,
    canonical_id,
    domain_key,
    email_key,
    name_key,
    resolve,
)
from pheasant.graph.provenance import REFERS_TO
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services.errors import EntityNotFound
from pheasant.sync import enrich_passes
from pheasant.sync.engine import SyncEngine

PAIRS = Path(__file__).parent / "fixtures" / "entity" / "pairs.json"

# ---------------------------------------------------------------------------
# 1. The rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("ServicePrincipal", "Service Principal"),
        ("The Terraform", "Terraform"),
        ("APIs", "API"),
        ("Logic Apps", "LogicApp"),
        ("Microsoft Corporation", "Microsoft"),
        ("Republic Services, Inc.", "Republic Services"),
        ("J.P. Morgan", "JP Morgan"),
        ("Nestlé S.A.", "Nestlé"),
        ("Access Policies", "Access Policy"),
        ("PostgreSQL", "PostgreSql"),
        ("HTTPServer", "Http Server"),
        ("Microsoft's", "Microsoft"),
    ],
)
def test_spellings_of_one_name_share_a_key(left: str, right: str) -> None:
    assert name_key(left) == name_key(right) is not None


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Window", "Windows"),
        ("CHECK", "Check"),
        ("HTTP", "HTTPS"),
        ("C++", "C#"),
        ("Delta Air Lines", "Delta Dental"),
        ("Azure Container", "Azure Container Apps"),
    ],
)
def test_different_names_keep_different_keys(left: str, right: str) -> None:
    assert name_key(left) != name_key(right)


def test_a_name_with_nothing_left_has_no_key() -> None:
    assert name_key("") is None
    assert name_key("The") is None
    assert name_key("A") is None


def test_domains_and_addresses_are_read_in_any_spelling() -> None:
    assert domain_key("https://www.Microsoft.com/en-us/") == "microsoft.com"
    assert domain_key("microsoft.com") == "microsoft.com"
    assert domain_key("not a domain") is None
    assert domain_key("ops@contoso.com") is None
    assert email_key("Jane.Doe@Example.com") == "jane.doe@example.com"
    assert email_key("contoso.com") is None


def test_the_strongest_signal_decides() -> None:
    assert resolve("Contoso", {"company_id": "42", "domain": "contoso.com"}).key == "company:42"
    assert resolve("Jane", {"email": "jane@contoso.com"}).key == "email:jane@contoso.com"
    assert resolve("Contoso", {"url": "https://contoso.com/about"}).key == "domain:contoso.com"
    assert resolve("contoso.com").key == "domain:contoso.com"
    assert resolve("The Contoso").key == "name:contoso"
    assert resolve("The") is None


def test_a_seed_gathers_its_names_and_a_shared_alias_joins_neither() -> None:
    seeds = Seeds.from_entries(
        [
            {
                "id": "gtm:1",
                "label": "Contoso Ltd",
                "names": ["Contoso"],
                "domains": ["contoso.com"],
            },
            {"id": "gtm:2", "label": "Fabrikam", "names": ["Fabrikam", "Northwind"]},
            {"id": "gtm:3", "label": "Northwind Traders", "names": ["Northwind"]},
        ]
    )
    by_name = resolve("The Contoso", seeds=seeds)
    by_domain = resolve("https://www.contoso.com", seeds=seeds)
    assert by_name.key == by_domain.key == "seed:gtm:1"
    assert by_name.seed_label == "Contoso Ltd"
    assert by_domain.signal == "seed:domain"
    assert resolve("Northwind", seeds=seeds) is None


def test_ambiguous_seed_retracts_a_prior_link_without_merging_the_claimants(tmp_path):
    from pheasant.graph.builder import GraphBuilder

    builder = GraphBuilder(PheasantConfig.model_validate(_raw(tmp_path, tmp_path / "ws")))
    builder.upsert_node("mention", "entity", "Northwind", {"source_id": "notes"})
    first = {
        "id": "one",
        "names": ["Northwind LLC"],
        "domains": ["shared.example.com"],
        "emails": ["shared@example.com"],
    }
    seeds = Seeds.from_entries([first])
    assert entity_registry.link_source(builder, "notes", seeds=seeds)["linked"] == 1
    ambiguous = Seeds.from_entries([first, {**first, "id": "two", "names": ["Northwind Inc"]}])
    assert resolve("Northwind", seeds=ambiguous) is None
    assert resolve("shared.example.com", seeds=ambiguous) is None
    assert resolve("shared@example.com", seeds=ambiguous) is None
    assert resolve("Northwind", {"company_id": "one"}, ambiguous).key == "company:one"
    result = entity_registry.link_source(builder, "notes", seeds=ambiguous)
    assert result["linked"] == 0 and result["moved"] == 1
    assert _canonical_view(builder.graph) == ([], [])
    assert builder.graph.has_node("mention")


def test_two_keys_never_share_a_node_id() -> None:
    keys = ["name:c++", "name:c#", "name:^CHECK", "name:check", "seed:gtm:1", "seed:gtm-1"]
    ids = {canonical_id("kb", key) for key in keys}
    assert len(ids) == len(keys)
    assert canonical_id("kb", "name:terraform") == "canonical_entity:kb:name:terraform"


def test_public_name_benchmark_counts_collisions_and_abstentions():
    from scripts.benchmark_entity_names import evaluate

    records = {"a": ["Northwind Inc", "Northwind"], "b": ["Northwind LLC"]}
    baseline = evaluate(records)
    assert baseline["correct_merges"] == 1
    assert baseline["cross_id_merges"] == 2
    assert baseline["precision"] == pytest.approx(1 / 3)
    seeds = Seeds.from_entries({"id": key, "names": names[:1]} for key, names in records.items())
    guarded = evaluate(records, seeds)
    assert guarded["abstained"] == 3
    assert guarded["precision"] is None
    assert guarded["duplicate_reduction"] == 0


# ---------------------------------------------------------------------------
# 2. Labelled pairs: the phase gate
# ---------------------------------------------------------------------------


def test_labelled_pairs_merge_precisely_and_halve_the_duplicates() -> None:
    pairs = json.loads(PAIRS.read_text(encoding="utf-8"))["pairs"]
    merged = []
    for pair in pairs:
        left, right = resolve(pair["a"]), resolve(pair["b"])
        merged.append(left is not None and right is not None and left.key == right.key)
    true_positive = sum(m and p["same"] for m, p in zip(merged, pairs, strict=True))
    false_positive = sum(m and not p["same"] for m, p in zip(merged, pairs, strict=True))
    duplicates = sum(p["same"] for p in pairs)

    assert len(pairs) >= 200
    precision = true_positive / (true_positive + false_positive)
    reduction = true_positive / duplicates
    assert precision >= 0.95, f"precision {precision:.3f}"
    assert reduction >= 0.60, f"duplicate reduction {reduction:.3f}"


# ---------------------------------------------------------------------------
# A region with two sources that name the same things differently
# ---------------------------------------------------------------------------

CORPUS = {
    "notes/gateway.md": (
        "# Gateway\n\nThe Kestrel Gateway rotates credentials. Service Principal "
        "logins go through Azure Key Vault.\n"
    ),
    "notes/private.md": (
        "# Private\n\nKestrelGateway and the Orion Ledger are covered here only.\n"
    ),
    "wiki/kestrel.md": (
        "# Kestrel\n\nOur Kestrel Gateway needs a ServicePrincipal. Logic Apps call it.\n"
    ),
    "wiki/logic.md": "# Logic\n\nEach Logic App posts to Azure Key Vault.\n",
}


def _write(workspace: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


def _raw(root: Path, workspace: Path, **sections: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "pheasant": {
            "name": "entities",
            "state_path": str(root / "state"),
            "workspace_root": str(workspace),
            "exports_path": str(root / "exports"),
        },
        "server": {"host": "127.0.0.1"},
        "storage": {"graph_snapshots": False},
        "assistant": {"provider": "none"},
        "sources": [
            {"name": "notes", "type": "markdown_folder", "path": str(workspace / "notes")},
            {"name": "wiki", "type": "markdown_folder", "path": str(workspace / "wiki")},
        ],
    }
    for section, values in sections.items():
        raw.setdefault(section, {}).update(values)
    return raw


def _canonical_view(graph: Any) -> tuple[list, list]:
    """Canonical nodes (id, label) and refers_to edges (mention, canonical)."""

    nodes = sorted(
        (str(node), str(attrs.get("label")))
        for node, attrs in graph.nodes(data=True)
        if attrs.get("type") == entity_registry.CANONICAL_TYPE
    )
    snapshot = list(graph.nodes(data=True))
    edges = sorted(
        (str(source), str(target))
        for node, _attrs in snapshot
        for source, target, parallel in graph.out_edges(node)
        if any(data.get("type") == REFERS_TO for data in parallel.values())
    )
    return nodes, edges


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("entities")
    workspace = root / "workspace"
    _write(workspace, CORPUS)
    config = PheasantConfig.model_validate(_raw(root, workspace, security={"acl_enforced": True}))
    tools = PheasantTools(config)
    for source in ("notes", "wiki"):
        tools.engine.sync_source(source, "full")
    acl = json.dumps({"allow": ["user:alice"], "public": False})
    tools.engine.state.execute(
        "UPDATE artifacts SET acl=? WHERE source_id=? AND relative_path=?",
        (acl, "notes", "private.md"),
    )
    tools.engine.reload_graph()
    client = TestClient(create_app(config, config_path=str(root / "pheasant.yaml")))
    return {"config": config, "tools": tools, "client": client, "kb": config.knowledge_base_id}


pytestmark = pytest.mark.module_database


# ---------------------------------------------------------------------------
# 3. The pass links mentions and leaves retrieval alone
# ---------------------------------------------------------------------------


def test_every_mention_refers_to_one_canonical_entity(region: dict[str, Any]) -> None:
    graph = region["tools"].engine.graph_builder.graph
    mentions = {
        str(node)
        for node, attrs in graph.nodes(data=True)
        if attrs.get("type") == entity_registry.MENTION_TYPE
    }
    nodes, edges = _canonical_view(graph)
    referred = [source for source, _target in edges]

    assert mentions and sorted(referred) == sorted(mentions), "one refers_to per mention"
    kestrel = canonical_id(region["kb"], "name:kestrelgateway")
    into = {source for source, target in edges if target == kestrel}
    sources = {graph.nodes[m]["source_id"] for m in into}
    assert sources == {"notes", "wiki"}, "two sources meet at one entity"
    assert len(into) >= 3, "The/Our/CamelCase spellings are one entity"
    assert dict(nodes)[kestrel] == "Kestrel Gateway", "the best spelling names it"
    assert canonical_id(region["kb"], "name:logicapp") in dict(nodes), "Logic Apps, Logic App"


def test_no_search_returns_a_canonical_entity(region: dict[str, Any]) -> None:
    found = region["tools"].search_context(
        region["kb"], "Kestrel Gateway", max_results=50, mode="graph"
    )
    types = {hit.get("node_type") or hit.get("type") for hit in found["results"]}
    assert entity_registry.CANONICAL_TYPE not in types
    assert not any(REFERS_TO == hit.get("edge_type") for hit in found["results"])


# ---------------------------------------------------------------------------
# 5. A card is what the caller may read
# ---------------------------------------------------------------------------


def test_a_card_lists_what_names_the_entity(region: dict[str, Any]) -> None:
    tools, kb = region["tools"], region["kb"]
    card = tools.get_entity(kb, name="the kestrel gateway", principal="user:alice")
    entity = card["entity"]

    assert entity["id"] == canonical_id(kb, "name:kestrelgateway")
    assert entity["label"] == "Kestrel Gateway"
    assert entity["type"] == "name"
    assert any(item["label"] == "Orion Ledger" for item in entity["related"])
    assert "KestrelGateway" in entity["aliases"]["items"]
    assert {s["source"] for s in entity["sources"]} == {"notes", "wiki"}
    paths = {(d["source"], d["path"]) for d in card["documents"]["items"]}
    assert paths == {("notes", "gateway.md"), ("notes", "private.md"), ("wiki", "kestrel.md")}
    mention = next(
        str(node)
        for node, attrs in tools.engine.graph_builder.graph.nodes(data=True)
        if attrs.get("type") == "entity" and attrs.get("label") == "KestrelGateway"
    )
    by_mention = tools.get_entity(kb, entity_id=mention, principal="user:alice")
    assert by_mention == card, "a mention id opens its entity's card"
    with pytest.raises(EntityNotFound):
        tools.get_entity(kb, entity_id=mention, principal="user:bob")


def test_a_mention_not_yet_linked_opens_the_entity_of_its_name(region: dict[str, Any]) -> None:
    # A source synced before the registry existed has mentions with no
    # refers_to edge until its next full sync; clicking one still opens a card.
    tools, kb = region["tools"], region["kb"]
    graph = tools.engine.graph_builder.graph
    stray = "entity:notes:unlinked-kestrel"
    graph.add_node(stray, type=entity_registry.MENTION_TYPE, label="Kestrel Gateway")
    try:
        by_stray = tools.get_entity(kb, entity_id=stray, principal="user:alice")
    finally:
        graph.remove_nodes_from([stray])
    assert by_stray == tools.get_entity(kb, name="Kestrel Gateway", principal="user:alice")


def test_a_hidden_spelling_is_not_on_the_card(region: dict[str, Any]) -> None:
    card = region["tools"].get_entity(region["kb"], name="Kestrel Gateway")

    assert all(item["label"] != "Orion Ledger" for item in card["entity"]["related"])
    assert "KestrelGateway" not in card["entity"]["aliases"]["items"]
    assert ("notes", "private.md") not in {
        (d["source"], d["path"]) for d in card["documents"]["items"]
    }


def test_member_only_short_kb_card_loses_access_on_revocation(region: dict[str, Any]) -> None:
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services import kb_access, kb_scope, knowledge_bases
    from pheasant.services.errors import UnknownKnowledgeBase

    tools = region["tools"]
    ctx = tools.services
    kb = "short-entity"
    member = "member@example.org"
    admin = Identity(principal="admin@example.org", method="entra_token", roles=("Admin",))
    reader = Identity(principal=member, method="entra_token", roles=("Reader",))
    token = bind_identity(admin)
    try:
        knowledge_bases.create(
            ctx, knowledge_bases.CreateRequest(name=kb, ttl_days=1, visibility="members")
        )
        kb_access.set_access(ctx, kb, kb_access.AccessChange(add_members=[member]))
        # Put just the wiki evidence into the short KB. The canonical node is regional.
        with ctx.state.conn:
            ctx.state.upsert_source(kb + "~wiki", kb, "wiki", "markdown_folder", "", True, {})
        ctx.state.execute(
            "UPDATE artifacts SET source_id=? WHERE source_id='wiki'", (kb + "~wiki",)
        )
        as_reader = bind_identity(reader)
        try:
            card = tools.get_entity(kb, name="Kestrel Gateway")
            assert card["documents"]["total"] == 1
            assert card["entity"]["sources"] == [{"source": kb + "~wiki", "documents": 1}]
            assert "Orion Ledger" not in json.dumps(card)
        finally:
            reset_identity(as_reader)
        kb_access.set_access(ctx, kb, kb_access.AccessChange(remove_members=[member]))
        as_reader = bind_identity(reader)
        try:
            with pytest.raises(UnknownKnowledgeBase):
                tools.get_entity(kb, entity_id=card["entity"]["id"])
        finally:
            reset_identity(as_reader)
    finally:
        ctx.state.execute(
            "UPDATE artifacts SET source_id='wiki' WHERE source_id=?", (kb + "~wiki",)
        )
        reset_identity(token)
        kb_scope.invalidate()


def test_an_entity_only_hidden_documents_name_is_404(region: dict[str, Any]) -> None:
    tools, kb = region["tools"], region["kb"]
    assert tools.get_entity(kb, name="Orion Ledger", principal="user:alice")["entity"]
    for principal in (None, "user:bob"):
        with pytest.raises(EntityNotFound):
            tools.get_entity(kb, name="Orion Ledger", principal=principal)
    hidden = _http(region, {"name": "Orion Ledger", "principal": "user:bob"})
    unknown = _http(region, {"name": "Nothing Like This"})
    assert hidden.status_code == unknown.status_code == 404, "never 403"
    assert hidden.json()["code"] == unknown.json()["code"] == "UNKNOWN_ENTITY"


def _http(region: dict[str, Any], params: dict[str, Any]) -> Any:
    return region["client"].get("/entities", params=params)


@pytest.mark.parametrize(
    ("params", "kwargs"),
    [
        ({"name": "Kestrel Gateway"}, {"name": "Kestrel Gateway"}),
        ({"name": "Azure Key Vault"}, {"name": "Azure Key Vault"}),
        (
            {"name": "Kestrel Gateway", "principal": "user:alice"},
            {"name": "Kestrel Gateway", "principal": "user:alice"},
        ),
    ],
)
def test_http_and_mcp_answer_alike(
    region: dict[str, Any], params: dict[str, Any], kwargs: dict[str, Any]
) -> None:
    over_http = _http(region, params)
    assert over_http.status_code == 200, over_http.text
    assert over_http.json() == region["tools"].get_entity(region["kb"], **kwargs)


@pytest.mark.parametrize(
    ("params", "kwargs", "status"),
    [
        ({"name": "Nothing Like This"}, {"name": "Nothing Like This"}, 404),
        ({"id": "chunk:nowhere"}, {"entity_id": "chunk:nowhere"}, 404),
        ({}, {}, 422),
    ],
)
def test_refusals_read_the_same_on_both_surfaces(
    region: dict[str, Any], params: dict[str, Any], kwargs: dict[str, Any], status: int
) -> None:
    over_http = _http(region, params)
    assert over_http.status_code == status
    with pytest.raises(Exception) as refused:
        region["tools"].get_entity(region["kb"], **kwargs)
    assert over_http.json()["detail"] == str(refused.value)


def test_an_answer_names_its_entities_as_chips(region: dict[str, Any]) -> None:
    """The entities a cited document mentions and the answer's text uses, in
    the order the text first uses them, each opening its card."""

    from pheasant.services.answer_entities import named

    payload = {
        "answer": "The Kestrel gateway rotates credentials through Azure Key Vault [1].",
        "citations": [
            {"source_id": "notes", "relative_path": "gateway.md"},
            {"source_id": "wiki", "relative_path": "logic.md"},
        ],
    }
    chips = named(region["tools"].services, payload)
    assert [chip["text"] for chip in chips] == ["Kestrel gateway", "Azure Key Vault"]
    for chip in chips:
        card = region["tools"].get_entity(region["kb"], entity_id=chip["id"])
        assert card["entity"]["id"] == chip["id"]
    # A name inside a longer one is not a chip of its own, and a lower-case
    # word is not a name.
    from pheasant.services.answer_entities import _outermost

    nested = [("a", (0, "Azure Key Vault")), ("b", (6, "Key Vault")), ("c", (20, "Key Vault"))]
    assert [target for target, _ in _outermost(nested)] == ["a", "c"]
    lower = {**payload, "answer": "the kestrel gateway rotates credentials"}
    assert named(region["tools"].services, lower) == []
    # Nor a phrase that only contains a capital ("use Key Vault references").
    phrase = {**payload, "answer": "the kestrel Gateway rotates credentials"}
    assert named(region["tools"].services, phrase) == []
    # Nothing cited, or a name the cited documents do not mention: no chip.
    assert named(region["tools"].services, {**payload, "citations": []}) == []
    other = {**payload, "citations": [{"source_id": "wiki", "relative_path": "logic.md"}]}
    assert [chip["text"] for chip in named(region["tools"].services, other)] == ["Azure Key Vault"]


def test_sentence_pronouns_are_not_names() -> None:
    from pheasant.services.answer_entities import _first_use

    assert _first_use("Nothing changed.", "Nothing") is None
    assert _first_use("Nothing Technology shipped.", "Nothing Technology") == 0


def test_an_answer_carries_the_same_chips_on_both_surfaces(region: dict[str, Any]) -> None:
    question = "What does the Kestrel Gateway do?"
    over_http = region["client"].post("/assistant/chat", json={"question": question})
    assert over_http.status_code == 200, over_http.text
    over_mcp = region["tools"].ask_knowledge_base(region["kb"], question)
    assert "entities" in over_http.json()
    assert over_http.json()["entities"] == over_mcp["entities"]
    for chip in over_mcp["entities"]:
        assert chip["text"] in over_mcp["answer"]


def test_a_lookup_is_fast(region: dict[str, Any]) -> None:
    """Lookup p95 under 150 ms (the phase's target), by name, through HTTP."""

    timings = []
    for _ in range(40):
        start = time.perf_counter()
        response = _http(region, {"name": "Kestrel Gateway"})
        timings.append((time.perf_counter() - start) * 1000)
        assert response.status_code == 200
    p95 = statistics.quantiles(timings, n=20)[18]
    assert p95 < 150, f"lookup p95 {p95:.1f} ms"


# ---------------------------------------------------------------------------
# 4. Incremental equals full, on both writers
# ---------------------------------------------------------------------------


EDITS = {
    # The only "Kestrel Gateway" spelling left in wiki becomes CamelCase, the
    # Orion Ledger loses its only mention, and a new entity arrives.
    "wiki/kestrel.md": "# Kestrel\n\nThe KestrelGateway needs a Vega Relay.\n",
    "notes/private.md": "# Private\n\nNothing named here.\n",
}


def test_an_edit_settles_entities_as_a_full_sync_would(
    tmp_path: Path, database_variable: Any
) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace, CORPUS)
    resident = SyncEngine(PheasantConfig.model_validate(_raw(tmp_path / "resident", workspace)))
    rows = SyncEngine(
        PheasantConfig.model_validate(
            _raw(tmp_path / "rows", workspace, storage={"dsn_env": database_variable()})
        ),
        defer_persisted_graph_load=True,
    )
    try:
        for engine in (resident, rows):
            for source in ("notes", "wiki"):
                engine.sync_source(source, "incremental")
        assert _stored(rows) == _stored(resident)
        _write(workspace, EDITS)
        for engine in (resident, rows):
            for source in ("notes", "wiki"):
                engine.sync_source(source, "incremental")
        incremental = _stored(resident)
        assert _stored(rows) == incremental, "the row writer writes what the resident one does"
        nodes = dict(incremental[0])
        kb = resident.config.knowledge_base_id
        assert canonical_id(kb, "name:orionledger") not in nodes, "its last mention went"
        assert canonical_id(kb, "name:vegarelay") in nodes
        assert nodes[canonical_id(kb, "name:kestrelgateway")] == "Kestrel Gateway"
        for engine in (resident, rows):
            for source in ("notes", "wiki"):
                engine.sync_source(source, "full")
        assert _stored(resident) == incremental, "incremental equals full"
        assert _stored(rows) == incremental
    finally:
        resident.close()
        rows.close()


def test_a_source_indexed_before_the_registry_links_every_mention_on_its_next_sync(
    tmp_path: Path, database_variable: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Prod's sources were indexed before the registry shipped, so an
    # incremental pass that linked only what changed left every other mention
    # unlinked until a full sync, which for a web or GTM source is a re-read.
    workspace = tmp_path / "workspace"
    _write(workspace, CORPUS)
    rows = SyncEngine(
        PheasantConfig.model_validate(
            _raw(tmp_path / "rows", workspace, storage={"dsn_env": database_variable()})
        ),
        defer_persisted_graph_load=True,
    )
    kb = rows.config.knowledge_base_id
    try:
        real = enrich_passes.entity_registry.link_source
        monkeypatch.setattr(enrich_passes.entity_registry, "link_source", lambda *a, **k: {})
        for source in ("notes", "wiki"):
            rows.sync_source(source, "incremental")
        for source in ("notes", "wiki"):  # as a region built before the registry
            rows.state.clear_fingerprint(entity_registry.linked_scope(kb, source))
        monkeypatch.setattr(enrich_passes.entity_registry, "link_source", real)
        assert not _stored(rows)[1]

        _write(workspace, {"notes/added.md": "# Added\n\nA short note.\n"})
        rows.sync_source("notes", "incremental")

        linked = {mention for mention, _target in _stored(rows)[1]}
        mentions = {
            str(key): attrs.get("source_id")
            for key, attrs in rows.graph_store.rows.iter_nodes(kb)
            if attrs.get("type") == entity_registry.MENTION_TYPE
        }
        notes = {key for key, source in mentions.items() if source == "notes"}
        assert notes and notes <= linked, "every mention of the changed source"
        assert not linked & {key for key, source in mentions.items() if source == "wiki"}
        assert not entity_registry.owes_whole(rows.state, kb, "notes")
        assert entity_registry.owes_whole(rows.state, kb, "wiki"), "until wiki syncs"

        # A source that does not change links on its next sync anyway: on
        # prod a GTM catalog synced with nothing ready and stayed unlinked.
        rows.sync_source("wiki", "incremental")
        linked = {mention for mention, _target in _stored(rows)[1]}
        wiki = {key for key, source in mentions.items() if source == "wiki"}
        assert wiki and wiki <= linked, "every mention of the unchanged source"
        assert not entity_registry.owes_whole(rows.state, kb, "wiki")
        calls = []
        monkeypatch.setattr(
            enrich_passes.entity_registry, "link_source", lambda *a, **k: calls.append(a) or {}
        )
        rows.sync_source("wiki", "incremental")
        assert not calls, "once linked, a sync that changes nothing links nothing"
    finally:
        rows.close()


def _stored(engine: SyncEngine) -> tuple[list, list]:
    """What the region holds, read from its rows: canonical nodes and refers_to edges."""

    store, kb = engine.graph_store.rows, engine.config.knowledge_base_id
    nodes = sorted(
        (str(key), str(attrs.get("label")))
        for key, attrs in store.iter_nodes(kb)
        if attrs.get("type") == entity_registry.CANONICAL_TYPE
    )
    edges = sorted(
        (str(a), str(b))
        for (a, b), parallel in store.iter_edges(kb)
        for attrs in parallel.values()
        if attrs.get("type") == REFERS_TO
    )
    return nodes, edges


def test_linking_reads_in_batches_whatever_the_mention_count(
    tmp_path: Path, database_variable: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full pass read each mention's edges, its target and the pair one
    statement at a time: 1,612 statements for one source, about 50 s at the
    hosted region's round trips, under the commit mutex. Batched, the count
    does not grow with the mentions."""

    import pheasant.persistence.pg_driver as pg_driver

    counting = {"on": False, "statements": 0}
    for cls in [c for c in vars(pg_driver).values() if isinstance(c, type)]:
        for name in ("execute", "executemany"):
            if name in vars(cls):
                original = vars(cls)[name]

                def counted(self, *args, _original=original, **kwargs):
                    counting["statements"] += counting["on"]
                    return _original(self, *args, **kwargs)

                monkeypatch.setattr(cls, name, counted)
    link_source = entity_registry.link_source
    measured: list[tuple[int, int]] = []

    def measuring(*args: Any, **kwargs: Any) -> dict[str, int]:
        counting.update(on=True, statements=0)
        try:
            result = link_source(*args, **kwargs)
        finally:
            counting["on"] = False
        measured.append((result["linked"], counting["statements"]))
        return result

    monkeypatch.setattr(entity_registry, "link_source", measuring)
    names = ["Kestrel", "Orion", "Vega", "Lyra", "Atlas", "Nimbus", "Corvid", "Pallas"]
    seen: dict[int, tuple[int, int]] = {}
    for size in (2, 8):
        workspace = tmp_path / f"ws{size}"
        _write(
            workspace,
            {
                f"notes/n{i}.md": f"# Note {i}\n\nThe {names[i]} Gateway talks to SharePoint.\n"
                for i in range(size)
            }
            | {"wiki/w.md": "# Wiki\n\nNothing here.\n"},
        )
        raw = _raw(tmp_path / f"r{size}", workspace, storage={"dsn_env": database_variable()})
        engine = SyncEngine(PheasantConfig.model_validate(raw), defer_persisted_graph_load=True)
        try:
            measured.clear()
            engine.sync_source("notes", "full")
            seen[size] = measured[0]
        finally:
            engine.close()
    small, large = seen[2], seen[8]
    assert large[0] > small[0], (small, large)  # more mentions were linked
    assert large[1] <= small[1] + 2, (small, large)  # in no more statements
