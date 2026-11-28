"""Generated file delivery and the required Python execution check."""

import io
import json
import zipfile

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
                    "content": f"# Routes\nThe host loads declared routes. [{cite.group()}]",
                    "files": [{"name": "totals.csv", "content": "name,total\nexample,6\n"}],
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


def test_document_image_and_code_bundle_delivers_real_files(region):  # noqa: F811
    class Model:
        def complete(self, system, prompt, **kwargs):
            drawing = {
                "background": "#EEF6FA",
                "shapes": [
                    {"kind": "rectangle", "box": [15, 15, 410, 160], "fill": "#152640"},
                    {"kind": "ellipse", "box": [720, 230, 120, 80], "fill": "#1A807C"},
                    {"kind": "text", "box": [34, 35, 0, 0], "fill": "#FFFFFF", "text": "Workshop"},
                ],
            }
            return json.dumps(
                {
                    "content": "# Workshop kit\n\nA set of files to use in the workshop.",
                    "files": [
                        {"name": name, "description": description, "content": content}
                        for name, description, content in [
                            ("card.png", "Workshop cover image.", json.dumps(drawing)),
                            (
                                "guide.docx",
                                "Editable instructions.",
                                "# Workshop\n\nOpen the files.",
                            ),
                            (
                                "guide.pdf",
                                "Print-ready instructions.",
                                "# Workshop\n\nOpen the files.",
                            ),
                            ("page.html", "Workshop web page.", "<!doctype html><h1>Workshop</h1>"),
                            ("hello.go", "Go greeting.", "package main\nfunc main() {}\n"),
                            ("notes.txt", "Plain-text notes.", "Bring a laptop."),
                        ]
                    ],
                }
            )

    coordinator = region.coordinator(llm=Model())
    start = coordinator.start(
        RunRequest(
            workload="build_content",
            question="Create card.png, guide.docx, guide.pdf, page.html, hello.go and notes.txt.",
            destination={"adapter": "artifact"},
            discovery="off",
        ),
        actor="local",
        client_key="full-format-kit",
    )
    final = coordinator.drive(start["run_id"])
    assert final["state"] == "succeeded", final["result"]
    record = artifacts.get(region.services, final["result"]["receipt"]["downstream_id"])
    assert "## Files created" in record["payload"]["answer"]
    assert "Editable instructions." in record["payload"]["answer"]
    archive = artifacts.export(region.services, record["id"], format="zip")
    with zipfile.ZipFile(io.BytesIO(archive.content)) as files:
        assert files.read("card.png").startswith(b"\x89PNG\r\n\x1a\n")
        assert files.read("guide.pdf").startswith(b"%PDF-")
        assert files.read("guide.docx").startswith(b"PK")
        assert b"<h1>Workshop" in files.read("page.html")
        assert b"package main" in files.read("hello.go")
        assert b"Print-ready instructions." in files.read("report.md")
    assert (
        "data:image/png;base64,"
        in artifacts.view(region.services, record["id"], file="card.png", mode="preview").content
    )
    check = next(
        v
        for v in coordinator.detail(start["run_id"])["verifications"]
        if v["criterion_id"] == "file-outputs"
    )
    assert check["outcome"] == "pass"
    assert len(check["observed"]["files"]) == 6


def test_markdown_is_not_a_pass_for_a_requested_png(region):  # noqa: F811
    class Model:
        def complete(self, *args, **kwargs):
            return json.dumps(
                {
                    "content": "# Illustration\n\nAn image was requested.",
                    "files": [{"name": "notes.txt", "content": "The illustration goes here."}],
                }
            )

    coordinator = region.coordinator(llm=Model())
    start = coordinator.start(
        RunRequest(
            workload="build_content",
            question="Create a PNG image of a tree.",
            destination={"adapter": "artifact"},
            discovery="off",
            max_repairs=0,
        ),
        actor="local",
        client_key="missing-image",
    )
    assert coordinator.drive(start["run_id"])["state"] == "partial"
    detail = coordinator.detail(start["run_id"])
    assert not detail["effects"]
    assert any(v["observed"].get("missing") == [".png"] for v in detail["verifications"])
