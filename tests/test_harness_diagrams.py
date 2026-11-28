"""Free-form build runs use evidence they read, including visual deliverables."""

import json

from pheasant_harness.diagrams import split
from pheasant_harness.models import RunRequest

from pheasant.services import artifacts
from tests.harness_support import region, write_tree  # noqa: F401


def test_build_without_fact_patterns_uses_verified_source_passages(region):  # noqa: F811
    source = write_tree(
        region.workspace / "protocol",
        {"extension.md": "# Extension protocol\n\nThe host loads declared extension routes.\n"},
    )
    final = region.run(
        workload="build_content",
        question="Build an extension protocol brief",
        inputs=[region.register(source)],
        discovery="off",
    )
    assert final["state"] == "succeeded", final["result"]
    assert "The host loads declared extension routes" in region.text(
        final["result"]["candidates"]["primary"]
    )


def test_architecture_visual_uses_read_evidence_and_delivers_a_diagram(region):  # noqa: F811
    passage = "The Pheasant host registers a GTM example route."
    source = write_tree(
        region.workspace / "extension",
        {"example.md": f"# Extension protocol\n\n{passage}\n"},
    )

    class DiagramModel:
        def complete(self, system, prompt, **kwargs):
            assert passage in prompt
            return json.dumps(
                {
                    "kind": "flow",
                    "title": "Extension protocol and GTM",
                    "nodes": [
                        {"id": "host", "label": "Pheasant host", "cites": [1]},
                        {"id": "gtm", "label": "GTM example route", "cites": [1]},
                    ],
                    "edges": [{"from": "host", "to": "gtm", "label": "Registers", "cites": [1]}],
                }
            )

    coordinator = region.coordinator(llm=DiagramModel())
    started = coordinator.start(
        RunRequest(
            workload="build_content",
            question="Create an image that describes the extension architectures and GTM example.",
            discovery="off",
            inputs=[region.register(source)],
            destination={"adapter": "artifact"},
        ),
        actor="local",
        client_key="architecture-visual",
    )
    final = coordinator.drive(started["run_id"])
    assert final["state"] == "succeeded", final["result"]
    text, visual = split(region.text(final["result"]["candidates"]["primary"]))
    assert "example.md" in text
    assert visual["visual"]["diagram"]["edges"][0]["to"] == "gtm"
    assert visual["visual"]["grounding"]["ratio"] == 1.0
    assert visual["citations"][0]["harness_evidence"] in text
    assert final["budget"]["spent"]["model_calls"] == 1
    record = artifacts.get(region.services, final["result"]["receipt"]["downstream_id"])
    files = {f["name"]: f for f in record["payload"]["files"]}
    assert "report.md" in files
    assert (
        json.loads(files["architecture.json"]["content"])["title"] == "Extension protocol and GTM"
    )
    png = artifacts.export(region.services, record["id"], file="architecture.png")
    assert png.media_type == "image/png"
    assert png.content.startswith(b"\x89PNG")
