"""Generated file delivery and the required Python execution check."""

import json

import pytest
from pheasant_harness import python_sandbox
from pheasant_harness.common import HarnessError
from pheasant_harness.generated_files import pack, unpack
from pheasant_harness.models import RunRequest

from pheasant.services import artifacts
from tests.harness_support import region, write_tree  # noqa: F401

FILES = [
    {"name": "doubler.py", "content": "def double(x):\n    return x * 2\n"},
    {
        "name": "test_doubler.py",
        "content": (
            "import unittest\nfrom doubler import double\n"
            "class DoubleTests(unittest.TestCase):\n"
            "    def test_double(self):\n        self.assertEqual(double(3), 6)\n"
        ),
    },
    {"name": "examples/result.json", "content": '{"result": 6}\n'},
]


def test_generated_bundle_rejects_invalid_file_content_and_paths():
    for files in (
        [{"name": "../result.txt", "content": "escaped"}],
        [{"name": "result.json", "content": "{oops}"}],
        [{"name": "result.csv", "content": "a,b\n1"}],
        [{"name": "report.md", "content": "reserved"}],
        [{"name": "a.txt/b.txt", "content": "nested"}, {"name": "A.txt", "content": "collision"}],
    ):
        with pytest.raises(HarnessError):
            unpack(pack("# Report", files))


@pytest.mark.parametrize("passed", [True, False])
def test_python_publishes_only_after_sandbox_check(region, monkeypatch, passed):  # noqa: F811
    class Model:
        def complete(self, system, prompt, **kwargs):
            assert "Build a doubler" in prompt
            return json.dumps({"content": "# Doubler\n\nUse double(x).", "files": FILES})

    submitted = []

    def execute(endpoint, files):
        submitted.extend(files)
        return {"success": passed, "tests": 1, "passed": int(passed), "report": "test receipt"}

    monkeypatch.setenv(
        "PHEASANT_HARNESS_PYTHON_SESSION_ENDPOINT",
        "https://eastus2.dynamicsessions.io/subscriptions/s/resourceGroups/r/sessionPools/p",
    )
    monkeypatch.setattr(python_sandbox, "_execute", execute)
    coordinator = region.coordinator(llm=Model())
    started = coordinator.start(
        RunRequest(
            workload="build_content",
            question="Build a doubler",
            output={"sandbox": "python"},
            destination={"adapter": "artifact"},
            acceptance=[{"id": "python-sandbox", "type": "contains", "text": "Doubler"}],
            max_repairs=0,
        ),
        actor="local",
        client_key="python-build",
    )
    final = coordinator.drive(started["run_id"])
    assert final["state"] == ("succeeded" if passed else "partial"), final["result"]
    detail = coordinator.detail(started["run_id"])
    check = next(v for v in detail["verifications"] if v["criterion_id"] == "python-sandbox")
    assert check["outcome"] == ("pass" if passed else "fail")
    assert submitted == FILES
    if not passed:
        assert not detail["effects"]
        return
    downstream = final["result"]["receipt"]["downstream_id"]
    record = artifacts.get(region.services, downstream)
    stored = {f["name"]: f["content"] for f in record["payload"]["files"]}
    assert stored["report.md"].startswith("# Doubler")
    assert all(stored[f["name"]] == f["content"] for f in FILES)


def test_build_content_saves_requested_file(region):  # noqa: F811
    source = write_tree(
        region.workspace / "facts",
        {"numbers.md": "# Extension protocol\n\nThe host loads declared extension routes.\n"},
    )

    class Model:
        def complete(self, system, prompt, **kwargs):
            import re

            cite = re.search(r"E[0-9a-f]{8}", prompt)
            assert cite
            return json.dumps(
                {
                    "actions": [],
                    "draft": {
                        "name": "answer.md",
                        "content": f"# Routes\nThe host loads declared routes. [{cite.group()}]",
                        "files": [{"name": "totals.csv", "content": "name,total\nexample,6\n"}],
                    },
                }
            )

    coordinator = region.coordinator(llm=Model())
    started = coordinator.start(
        RunRequest(
            workload="build_content",
            question="Build an extension protocol brief with a CSV",
            inputs=[region.register(source)],
            destination={"adapter": "artifact"},
            discovery="off",
        ),
        actor="local",
        client_key="csv-build",
    )
    final = coordinator.drive(started["run_id"])
    assert final["state"] == "succeeded", coordinator.detail(started["run_id"])
    record = artifacts.get(region.services, final["result"]["receipt"]["downstream_id"])
    assert {"name": "totals.csv", "content": "name,total\nexample,6\n"}.items() <= (
        next(f for f in record["payload"]["files"] if f["name"] == "totals.csv").items()
    )
