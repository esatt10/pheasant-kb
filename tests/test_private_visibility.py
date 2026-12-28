from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from fastapi.testclient import TestClient  # noqa: E402

from pheasant.api.app import create_app  # noqa: E402
from pheasant.config.schema import PheasantConfig  # noqa: E402
from pheasant.mcp_server.tools import PheasantTools  # noqa: E402
from pheasant.persistence import private_scope, workspace_scope  # noqa: E402
from pheasant.security import workers  # noqa: E402
from pheasant.services import kb_scope, workspaces  # noqa: E402
from pheasant.telemetry.usage import METER  # noqa: E402
from tests.test_entra_identity import BASE, CLIENT, TENANT, Tenant  # noqa: E402

OPERATOR = "00000000-0000-0000-0000-0000000000a0"
KB = "dana-notes"
SECRET = {"plan.md": "# Zeppelin\n\nThe zeppelin launch window opens on the ninth.\n"}
SHARED = {"guide.md": "# Gateway\n\nThe gateway rotates credentials nightly.\n"}


def _write(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_bytes(text.encode("utf-8"))


def _config(root: Path, row_security: bool = True) -> PheasantConfig:
    for name in ("ws", "state", "exports"):
        (root / name).mkdir(parents=True, exist_ok=True)
    _write(root / "ws" / "home", SHARED)
    _write(root / "ws" / "dana", SECRET)
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "region",
                "defaults": "standalone",
                "workspace_root": str(root / "ws"),
                "state_path": str(root / "state"),
                "exports_path": str(root / "exports"),
            },
            "storage": {"row_security": row_security, "graph_snapshots": False},
            "security": {
                "api_auth": {"token_env": "PHEASANT_API_TOKEN"},
                "entra": {
                    "enabled": True,
                    "tenant_id": TENANT,
                    "client_id": CLIENT,
                    "public_url": "https://region.example.test",
                    "delegated_access": True,
                    "role_assignments": {OPERATOR: "Admin"},
                },
            },
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(root / "ws" / "home"),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    config.artifacts.index_on_save = False
    return config


def _person(tenant: Tenant, name: str, n: int) -> dict[str, str]:
    return {
        "Authorization": "Bearer "
        + tenant.sign(
            tenant.claims(oid=f"00000000-0000-0000-0000-{n:012d}", preferred_username=name)
        )
    }


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    from pheasant.security import entra

    tenant = Tenant()
    monkeypatch.setattr(entra, "_http_json", tenant.http)
    monkeypatch.setenv("PHEASANT_API_TOKEN", "shared-admin")
    config = _config(tmp_path)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    client = TestClient(app, base_url=BASE, follow_redirects=False)
    client.__enter__()
    op = {
        "Authorization": "Bearer "
        + tenant.sign(tenant.claims(oid=OPERATOR, preferred_username="op@host.example", roles=[]))
    }
    for email, role in (("dana@example.com", "Contributor"), ("eve@example.com", "Reader")):
        granted = client.post("/access/grants", json={"email": email, "role": role}, headers=op)
        assert granted.status_code == 200, granted.text
    dana = _person(tenant, "dana@example.com", 30)
    made = client.post("/knowledge-bases", json={"name": KB, "visibility": "private"}, headers=dana)
    assert made.status_code == 200, made.text
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(workers.SYNCS):
        tools.register_source(
            KB,
            "notes",
            "markdown_folder",
            path=str(tmp_path / "ws" / "dana"),
            include=["**/*.md"],
        )
    with workspace_scope.system():
        tools.engine.sync_source(f"{KB}~notes", "full")
    kb_scope.invalidate()
    workspaces.invalidate()
    private_scope.invalidate()
    yield {
        "client": client,
        "tools": tools,
        "state": app.state.state,
        "op": op,
        "dana": dana,
        "eve": _person(tenant, "eve@example.com", 31),
        "token": {"Authorization": "Bearer shared-admin"},
        "tenant": tenant,
    }
    client.__exit__(None, None, None)
    app.state.engine.close()
    tools.engine.close()
    METER.unbind()
    workspace_scope.configure("")


def _paths(payload: dict[str, Any]) -> set[str]:
    return {str(hit.get("relative_path") or hit.get("path") or "") for hit in payload["results"]}


def _search(region: dict[str, Any], who: str, query: str, **extra: Any) -> set[str]:
    answer = region["client"].post("/search", json={"query": query, **extra}, headers=region[who])
    assert answer.status_code == 200, answer.text
    return _paths(answer.json())


HEADER = "X-Pheasant-Knowledge-Base"
NODE = f"file:{KB}~notes:plan.md:branch=none"


def test_rows_of_a_private_kb_are_stamped_with_its_owner(region: dict[str, Any]) -> None:
    with workspace_scope.system():
        rows = region["state"].rows(
            "SELECT DISTINCT source_id, private_owner FROM chunks ORDER BY source_id"
        )
        fts = region["state"].rows(
            "SELECT private_owner FROM chunks_fts WHERE source_id = ?", (f"{KB}~notes",)
        )
    assert {(r["source_id"], r["private_owner"]) for r in rows} == {
        ("docs", None),
        (f"{KB}~notes", "dana@example.com"),
    }
    assert fts and {r["private_owner"] for r in fts} == {"dana@example.com"}


def _refused(response: Any, status: int, codes: set[str]) -> None:
    assert response.status_code == status, response.text
    assert response.json().get("code") in codes, response.text


def test_only_the_owner_reads_private_content_admins_included(region: dict[str, Any]) -> None:
    client = region["client"]
    assert _search(region, "dana", "zeppelin launch", knowledge_base=KB) == {"plan.md"}
    for who in ("eve", "op", "token"):
        assert "plan.md" not in _search(region, who, "zeppelin launch"), who
    _refused(
        client.post(
            "/search", json={"query": "zeppelin", "knowledge_base": KB}, headers=region["eve"]
        ),
        404,
        {"UNKNOWN_KNOWLEDGE_BASE"},
    )
    for who in ("op", "token"):
        scoped = client.post(
            "/search", json={"query": "zeppelin", "knowledge_base": KB}, headers=region[who]
        )
        assert scoped.status_code == 200, scoped.text
        assert scoped.json()["results"] == [], who
    assert _search(region, "eve", "gateway credentials") == {"guide.md"}


def test_the_policy_holds_at_the_database_not_in_the_api(region: dict[str, Any]) -> None:
    state = region["state"]
    tables = ("chunks", "artifacts", "chunks_fts", "graph_nodes", "sources")
    for who, sees in (("dana@example.com", True), ("op@host.example", False), ("", False)):
        with workspace_scope.as_principal(who):
            for table in tables:
                column = "name" if table == "sources" else "source_id"
                n = state.rows(
                    f"SELECT count(*) AS n FROM {table} WHERE {column} = ?", (f"{KB}~notes",)
                )[0]["n"]
                assert (int(n) > 0) is sees, (who, table)
    with workspace_scope.system():
        assert state.rows("SELECT count(*) AS n FROM chunks WHERE source_id = ?", (f"{KB}~notes",))[
            0
        ]["n"]
    policies = {
        str(r["tablename"])
        for r in state.rows(
            "SELECT tablename FROM pg_policies WHERE policyname = ? AND permissive = 'RESTRICTIVE'",
            (private_scope.POLICY,),
        )
    }
    assert {"chunks", "artifacts", "chunks_fts", "graph_nodes", "graph_nodes_fts"} <= policies
    assert set(private_scope.ARTIFACT_TABLES) <= policies
    admin_bypass = state.rows(
        "SELECT policyname FROM pg_policies WHERE qual ILIKE '%admin%' OR qual ILIKE '%role%'"
    )
    assert admin_bypass == []


def test_admins_see_metadata_and_true_sizes_never_content(region: dict[str, Any]) -> None:
    client = region["client"]
    listed = client.get("/knowledge-bases", headers=region["op"]).json()
    entry = next(kb for kb in listed["knowledge_bases"] if kb["id"] == KB)
    assert entry["visibility"] == "private" and entry["owner"] == "dana@example.com"
    assert entry["documents"] == 1 and entry["bytes"] > 0
    assert "zeppelin" not in str(listed).lower()
    hidden = client.get("/knowledge-bases", headers=region["eve"]).json()
    assert KB not in {kb["id"] for kb in hidden["knowledge_bases"]}
    scoped = {**region["op"], HEADER: KB}
    docs = client.get("/documents", headers=scoped)
    assert docs.status_code == 200, docs.text
    assert "plan.md" not in docs.text
    for path in ("/documents/content", "/documents/raw"):
        _refused(
            client.get(path, params={"source_name": "notes", "path": "plan.md"}, headers=scoped),
            404,
            {"UNKNOWN_DOCUMENT", "UNKNOWN_SOURCE"},
        )
    _refused(
        client.get(f"/sources/{KB}~notes/export", params={"format": "jsonl"}, headers=scoped),
        404,
        {"UNKNOWN_SOURCE"},
    )


def test_graph_walks_return_nothing_private_to_others(region: dict[str, Any]) -> None:
    client = region["client"]
    for who in ("op", "eve", "token"):
        for path in ("/graph/neighbors", "/graph/slice"):
            _refused(
                client.get(path, params={"node_id": NODE, "depth": 1}, headers=region[who]),
                404,
                {"UNKNOWN_NODE"},
            )
    owner = client.get(
        "/graph/neighbors", params={"node_id": NODE, "depth": 1}, headers=region["dana"]
    )
    assert owner.status_code == 200, owner.text


def test_a_composition_digest_never_names_a_private_document(region: dict[str, Any]) -> None:
    from pheasant.services import ServiceContext, fluid_cut

    context = ServiceContext(config=region["tools"].config, state=region["state"], searcher=None)
    documents = (
        {"origin": "o", "id": "a", "source": f"{KB}~notes", "path": "plan.md", "sha256": "x"},
        {"origin": "o", "id": "b", "source": "docs", "path": "guide.md", "sha256": "y"},
        {
            "origin": "o",
            "id": "c",
            "source": "docs",
            "path": "guide.md",
            "permitted_paths": [
                {"source": f"{KB}~notes", "path": "plan.md"},
                {"source": "docs", "path": "guide.md"},
            ],
        },
    )
    with workspace_scope.as_principal("eve@example.com"):
        seen = fluid_cut.admitted_documents(context, documents)
    assert [d["id"] for d in seen] == ["b", "c"]
    assert seen[1]["permitted_paths"] == [{"source": "docs", "path": "guide.md"}]
    with workspace_scope.as_principal("dana@example.com"):
        owner = fluid_cut.admitted_documents(context, documents)
    assert len(owner) == 3
    assert fluid_cut._digest(seen, 1) != fluid_cut._digest(owner, 1)


def test_worker_threads_carry_the_callers_scope_or_see_nothing_private(
    region: dict[str, Any],
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from pheasant.security.authorization import background_target

    state = region["state"]

    def count() -> int:
        return int(
            state.rows("SELECT count(*) AS n FROM chunks WHERE source_id = ?", (f"{KB}~notes",))[0][
                "n"
            ]
        )

    found: dict[str, int] = {}

    def bare() -> None:
        found["bare"] = count()

    thread = threading.Thread(target=bare)
    thread.start()
    thread.join()
    with workspace_scope.as_principal("eve@example.com"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            found["pool_eve"] = pool.submit(count).result()
    with workspace_scope.as_principal("dana@example.com"):
        carried = background_target(lambda: found.__setitem__("dana", count()))
    worker = threading.Thread(target=carried)
    worker.start()
    worker.join()
    assert found == {"bare": 0, "pool_eve": 0, "dana": found["dana"]}
    assert found["dana"] > 0


def test_making_it_shared_takes_effect_for_others(region: dict[str, Any]) -> None:
    client = region["client"]
    changed = client.patch(
        f"/knowledge-bases/{KB}", json={"visibility": "everyone"}, headers=region["dana"]
    )
    assert changed.status_code == 200, changed.text
    private_scope.invalidate()
    kb_scope.invalidate()
    assert (
        region["state"].rows("SELECT count(*) AS n FROM chunks WHERE private_owner IS NOT NULL")[0][
            "n"
        ]
        == 0
    )
    assert "plan.md" in _search(region, "eve", "zeppelin launch", knowledge_base=KB)
    audit = region["state"].rows(
        "SELECT action FROM audit_events WHERE entity_id = ? ORDER BY created_at", (KB,)
    )
    assert "knowledge_base.visibility_changed" in {r["action"] for r in audit}
    again = client.patch(
        f"/knowledge-bases/{KB}", json={"visibility": "private"}, headers=region["dana"]
    )
    assert again.status_code == 200, again.text
    private_scope.invalidate()
    kb_scope.invalidate()
    assert "plan.md" not in _search(region, "eve", "zeppelin launch")


def test_a_folder_or_document_can_be_marked_private(region: dict[str, Any]) -> None:
    client = region["client"]
    marked = client.patch(
        "/documents/private",
        json={"source": "docs", "path": "guide.md", "folder": False, "private": True},
        headers=region["dana"],
    )
    assert marked.status_code == 200, marked.text
    private_scope.invalidate()
    assert "guide.md" not in _search(region, "eve", "gateway credentials")
    assert "guide.md" in _search(region, "dana", "gateway credentials")
    refused = client.patch(
        "/documents/private",
        json={"source": "docs", "path": "guide.md", "folder": False, "private": False},
        headers=region["eve"],
    )
    assert refused.status_code == 403
    shared = client.patch(
        "/documents/private",
        json={"source": "docs", "path": "guide.md", "folder": False, "private": False},
        headers=region["dana"],
    )
    assert shared.status_code == 200, shared.text
    private_scope.invalidate()
    assert "guide.md" in _search(region, "eve", "gateway credentials")


def test_vector_hits_are_readmitted_under_the_callers_policy(region: dict[str, Any]) -> None:
    from pheasant.persistence.visibility import admit

    state = region["state"]
    hits = [
        {
            "id": f"file:{KB}~notes:plan.md:branch=none#chunk=0",
            "type": "chunk",
            "artifact_id": f"file:{KB}~notes:plan.md:branch=none",
            "source_id": f"{KB}~notes",
        },
        {
            "id": "file:docs:guide.md:branch=none#chunk=0",
            "type": "chunk",
            "artifact_id": "file:docs:guide.md:branch=none",
            "source_id": "docs",
        },
    ]
    with workspace_scope.as_principal("eve@example.com"):
        assert [h["source_id"] for h in admit(state, hits)] == ["docs"]
    with workspace_scope.as_principal("dana@example.com"):
        assert len(admit(state, hits)) == 2


def test_private_is_refused_without_forced_row_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.security import entra

    tenant = Tenant()
    monkeypatch.setattr(entra, "_http_json", tenant.http)
    monkeypatch.setenv("PHEASANT_API_TOKEN", "shared-admin")
    workspace_scope.configure("")
    config = _config(tmp_path, row_security=False)
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(app, base_url=BASE) as client:
        refused = client.post(
            "/knowledge-bases",
            json={"name": "nope-kb", "visibility": "private"},
            headers={"Authorization": "Bearer shared-admin"},
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "PRIVATE_NEEDS_ROW_SECURITY"
    app.state.engine.close()
    METER.unbind()


def test_disabling_the_owner_freezes_and_schedules_the_purge(region: dict[str, Any]) -> None:
    client = region["client"]
    disabled = client.post(
        "/access/disabled", json={"person": "dana@example.com"}, headers=region["op"]
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["frozen_knowledge_bases"] == [KB]
    row = region["state"].rows(
        "SELECT status, purge_after FROM knowledge_base_lifecycle WHERE kb_id=?", (KB,)
    )[0]
    assert row["status"] == "purge_scheduled" and row["purge_after"]
    assert "plan.md" not in _search(region, "op", "zeppelin launch")


def test_admin_suspend_is_audited_and_the_owner_is_told(region: dict[str, Any]) -> None:
    client = region["client"]
    suspended = client.post(f"/knowledge-bases/{KB}/archive", headers=region["op"])
    assert suspended.status_code == 200, suspended.text
    notices = region["state"].rows(
        "SELECT principal, reason FROM watch_notices WHERE kb_id = ?", (KB,)
    )
    assert {(r["principal"], r["reason"]) for r in notices} == {
        ("dana@example.com", "knowledge_base_suspended")
    }
    audit = region["state"].rows("SELECT action FROM audit_events WHERE entity_id = ?", (KB,))
    assert "knowledge_base.admin_suspended" in {r["action"] for r in audit}
