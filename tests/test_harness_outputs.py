"""A run's outputs are visible: where they went, their folder, their files as a tree.

Also the agent's way to follow a run without polling (``harness_wait_run``) and
the journal notification both it and the run page's stream wait on.
"""

import json
import threading
import time

from fastapi.testclient import TestClient
from pheasant_harness import journal_push, outputs, service
from pheasant_harness.models import RunRequest

from pheasant.api.app import create_app
from pheasant.services import artifacts
from tests.harness_support import region, write_tree  # noqa: F401

FILES = [
    {"name": "doubler.py", "content": "def double(x):\n    return x * 2\n"},
    {"name": "examples/result.json", "content": '{"result": 6}\n'},
]


class Model:
    def complete(self, system, prompt, **kwargs):
        import re

        cite = re.search(r"E[0-9a-f]{8}", prompt)
        body = f"# Doubler\n\nThe doubler returns twice its input. [{cite.group()}]" if cite else ""
        return json.dumps({"content": body or "# Doubler", "files": FILES})


def _build(region, *, destination="artifact", client_key="outputs"):  # noqa: F811
    source = write_tree(
        region.workspace / f"facts-{client_key}",
        {"doubler.md": "# Doubler\n\nThe doubler returns twice its input.\n"},
    )
    coordinator = region.coordinator(llm=Model())
    started = coordinator.start(
        RunRequest(
            workload="build_content",
            question="Build a doubler kit with a Python file and a JSON example",
            inputs=[region.register(source)],
            destination={"adapter": destination, "target": "Doubler kit"},
            discovery="off",
        ),
        actor="local",
        client_key=client_key,
    )
    return coordinator, started["run_id"]


def test_tree_nests_folders_first_and_counts_files():
    nodes = outputs.tree(
        [
            {"path": "report.md", "bytes": 3},
            {"path": "src/b.py", "bytes": 1},
            {"path": "src/deep/a.py", "bytes": 2},
        ]
    )
    assert [n["name"] for n in nodes] == ["src", "report.md"]
    src = nodes[0]
    assert src["type"] == "folder" and src["files"] == 2 and src["path"] == "src"
    assert [c["name"] for c in src["children"]] == ["deep", "b.py"]
    assert src["children"][0]["children"][0]["path"] == "src/deep/a.py"


def test_session_is_readable_and_still_matches_the_operation():
    op = "op_" + "a1b2c3d4e5f6" + "0" * 12
    session = outputs.session_for("Quarterly revenue model, with notes!", op)
    assert session.endswith("--a1b2c3d4e5f6") and len(session) <= 40
    assert session.startswith("quarterly-revenue-model")
    assert outputs.matches_session(session, op)
    assert outputs.matches_session(op, op)  # what older saves used
    assert not outputs.matches_session("other--ffffffffffff", op)


def test_saved_artifact_outputs_name_the_folder_files_and_where_to_open_them(region):  # noqa: F811
    coordinator, run_id = _build(region)
    final = coordinator.drive(run_id)
    assert final["state"] == "succeeded", final["result"]
    answer = service.run_outputs(region.services, run_id)
    saved = [o for o in answer["outputs"] if o["kind"] == "artifact"]
    assert len(saved) == 1, answer
    item = saved[0]
    record = artifacts.get(region.services, item["artifact_id"])
    assert item["folder"] == record["folder"]
    # The folder reads as the run's title, not as an operation id.
    session = item["folder"].split("/")[-2]
    assert session.startswith("doubler-kit--") and "op_" not in item["folder"]
    assert item["location"] == f"artifacts/{item['folder']}"
    paths = {f["path"] for f in item["files"]}
    assert {"report.md", "doubler.py", "examples/result.json"} <= paths
    by_path = {f["path"]: f for f in item["files"]}
    assert by_path["doubler.py"]["bytes"] == len(FILES[0]["content"].encode())
    assert by_path["doubler.py"]["location"] == f"{item['folder']}/doubler.py"
    assert any(n["type"] == "folder" and n["name"] == "examples" for n in item["tree"])
    assert item["links"]["artifact"] == f"/artifacts?artifact={item['artifact_id']}"
    assert item["links"]["taxonomy"] == {"source": "artifacts", "path": item["folder"]}
    assert answer["summary"]["location"] == item["location"]
    # The detail view carries the same answer, so the run page needs no second call.
    assert service.run_detail(region.services, run_id)["outputs"] == answer


def test_reconciliation_finds_the_artifact_under_the_readable_session(region):  # noqa: F811
    from pheasant_harness.delivery import ArtifactAdapter

    coordinator, run_id = _build(region, client_key="reconcile")
    coordinator.drive(run_id)
    effect = region.services.state.rows(
        "SELECT operation_id, downstream_id FROM harness_effects WHERE run_id=?", (run_id,)
    )[0]
    adapter = ArtifactAdapter(coordinator.harness)
    found = adapter.reconcile(effect["operation_id"], "Doubler kit", "sha256:x")
    assert found["status"] == "committed"
    assert found["downstream_id"] == effect["downstream_id"]


def test_a_verified_result_not_yet_delivered_is_listed_as_a_draft(region):  # noqa: F811
    coordinator, run_id = _build(region, client_key="draft")
    run = coordinator.runs.get(run_id)
    digest = coordinator.harness.blobs.put(
        b"# Doubler\n\n```pheasant-files\n" + json.dumps({"files": FILES}).encode() + b"\n```\n"
    )
    answer = outputs.outputs(
        coordinator.harness, {**run, "result": {"candidates": {"primary": digest}}}
    )
    drafts = [o for o in answer["outputs"] if o["kind"] == "draft"]
    assert drafts and drafts[0]["saved"] is False
    assert drafts[0]["files"][0]["path"] == "report.md"


def test_outputs_over_http_match_the_service(region):  # noqa: F811
    coordinator, run_id = _build(region, client_key="http")
    coordinator.drive(run_id)
    with TestClient(create_app(region.config)) as client:
        response = client.get(f"/harness/runs/{run_id}/outputs")
    assert response.status_code == 200, response.text
    assert response.json() == service.run_outputs(region.services, run_id)


def test_wait_returns_new_events_at_once_and_times_out_when_nothing_moves(region):  # noqa: F811
    coordinator, run_id = _build(region, client_key="wait")
    first = service.wait_run(region.services, run_id, 0, timeout=5)
    assert first["events"] and not first["timed_out"]
    last = first["next_after_seq"]
    started = time.monotonic()
    idle = service.wait_run(region.services, run_id, last + 10_000, timeout=0.3)
    assert idle["timed_out"] and not idle["events"]
    assert 0.25 <= time.monotonic() - started < 3
    assert idle["status"]["run_id"] == run_id


def test_wait_wakes_on_the_journal_notification_not_the_backstop(region):  # noqa: F811
    coordinator, run_id = _build(region, client_key="wake")
    seq = coordinator.runs.get(run_id)["last_seq"]
    result: dict = {}

    def waiter():
        result["answer"] = service.wait_run(region.services, run_id, seq, timeout=20)
        result["at"] = time.monotonic()

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.3)
    appended = time.monotonic()
    coordinator.runs.append(run_id, "note", {"text": "moved"})
    thread.join(10)
    assert result["answer"]["events"][0]["type"] == "note"
    # Well inside the backstop: the append woke it.
    assert result["at"] - appended < journal_push.BACKSTOP_SECONDS / 2


def test_wait_over_http_holds_no_worker_thread_and_answers(region):  # noqa: F811
    coordinator, run_id = _build(region, client_key="http-wait")
    with TestClient(create_app(region.config)) as client:
        response = client.get(f"/harness/runs/{run_id}/wait", params={"timeout": 1})
    assert response.status_code == 200, response.text
    assert response.json()["events"]


def test_journal_push_crosses_processes_over_nats(region):  # noqa: F811
    """Two notifiers on one broker: an append announced by one wakes a waiter on the other."""
    import os

    from pheasant.sync.graph_events import NatsGraphNotifier

    servers = [os.environ.get("PHEASANT_TEST_NATS_URL", "nats://127.0.0.1:14222")]
    kb = f"journal-test-{time.time_ns()}"
    publisher = journal_push._Remote(NatsGraphNotifier(servers), kb)
    listener = journal_push._Remote(NatsGraphNotifier(servers), kb)
    try:
        assert publisher.start() and listener.start()
        run_id = f"run_{time.time_ns()}"
        time.sleep(0.2)
        publisher.announce(run_id, 7)
        assert journal_push.wait(run_id, 6, timeout=5)
    finally:
        publisher.notifier.close()
        listener.notifier.close()


def test_agent_profile_can_follow_answer_stop_and_collect():
    from pheasant_harness.plugin import extension

    profile = set(extension().mcp_profiles["agent"])
    assert {
        "harness_wait_run",
        "harness_run_outputs",
        "harness_resume_run",
        "harness_decide_approval",
        "harness_cancel_run",
        "harness_attach_files",
    } <= profile
    assert "harness_resolve_effect" not in profile
