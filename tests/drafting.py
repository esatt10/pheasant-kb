from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

RESTARTS = """# Nightly restarts

The filewatch daemon restarts nightly at 03:00 UTC.

If the restart fails twice in a row, the on-call rota is told by the runbook.

The canary step was retired in November.
"""
BACKUPS = """# Backup window

The backup window runs from 03:00 to 03:45 UTC.

The morning report reads the index at 04:30 UTC.
"""
OWNERS = """# Restart owners

Platform leads approve every change to the restart schedule.

The restart schedule never changes without an approval.
"""

REQUEST = "a decision memo on moving the nightly restart, for the platform leads"


def seed(config: Any) -> Path:
    folder = next(Path(s.path) for s in config.sources if s.name == "architecture-notes")
    for name, text in (("restarts", RESTARTS), ("backups", BACKUPS), ("owners", OWNERS)):
        (folder / f"{name}.md").write_text(text, encoding="utf-8")
    return folder


class ScriptedModel:
    provider = "scripted"
    model_id = "scripted-1"
    last_failure = None

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.sections: dict[str, str] = {}
        self.verdicts: dict[str, str] = {}
        self.contradicts: set[str] = set()
        self.shape: dict[str, Any] = {}
        self.rewrite = ""

    def with_deadline(self, *_args: Any, **_options: Any) -> ScriptedModel:
        return self

    def of(self, kind: str) -> list[str]:
        return [prompt for name, prompt in self.calls if name == kind]

    def try_complete(self, system: str, prompt: str, **options: Any) -> str | None:
        return self.complete(system, prompt, **options)

    def complete(self, system: str, prompt: str, **_options: Any) -> str:
        if system.startswith("You prepare a document brief"):
            self.calls.append(("shape", prompt))
            return json.dumps(self.shape)
        if system.startswith("You check sentences"):
            self.calls.append(("check", prompt))
            return json.dumps({"sentences": [self._judge(*pair) for pair in _sentences(prompt)]})
        if system.startswith("You compare added sentences"):
            self.calls.append(("oppose", prompt))
            return json.dumps(
                {
                    "sentences": [
                        {"id": key, "contradicts": text in self.contradicts, "why": "it differs"}
                        for key, text in _sentences(prompt)
                    ]
                }
            )
        if system.startswith("You write one section"):
            self.calls.append(("write", f"{system}\n{prompt}"))
            title = re.search(r"Section to write: (.+)", prompt).group(1)
            return self.sections.get(title, f"GAP: The sources don't cover {title}.")
        self.calls.append(("rewrite", prompt))
        return self.rewrite

    def _judge(self, key: str, text: str) -> dict[str, Any]:
        verdict = self.verdicts.get(text, "supported")
        return {
            "id": key,
            "claims": [{"claim": text, "verdict": verdict, "passage": 0, "quote": text}],
        }


def _sentences(prompt: str) -> list[tuple[str, str]]:
    return re.findall(r'<sentence id="([^"]+)">(.*?)</sentence>', prompt, re.S)


FACT = "The filewatch daemon restarts nightly at 03:00 UTC."
WINDOW = "The backup window runs from 03:00 to 03:45 UTC."
APPROVAL = "Platform leads approve every change to the restart schedule."
IDEA = "Moving the restart could hide a clash with other nightly work."
SECOND = "A quieter hour may also mean a slower response."
THIRD = "Another team might rely on the current time without saying so."


def cite(draft: dict[str, Any], text: str) -> str:
    for source in draft["sources"]:
        if text in " ".join(source["text"].split()):
            return f"[{source['index']}]"
    raise AssertionError(f"no source of the draft holds {text!r}")


def script(model: ScriptedModel, draft: dict[str, Any]) -> None:
    model.sections = {
        "Recommendation": (
            "HEADING: Move the restart, once the platform leads approve it\n\n"
            f"{APPROVAL} {cite(draft, APPROVAL)} This is the simplest change to make. [+]"
        ),
        "Options": (
            "HEADING: Two options are open\n\n| Option | What it means | Sources |\n"
            "| --- | --- | --- |\n"
            f"| Keep | The daemon restarts at 03:00 UTC | {cite(draft, FACT)} |\n"
            f"| Move | Leads approve the change | {cite(draft, APPROVAL)} |"
        ),
        "Evidence": f"HEADING: The restart runs at 03:00\n\n- {FACT} {cite(draft, FACT)}",
        "Risks": (
            f"HEADING: Two things could go wrong\n\n- {IDEA} [+]\n- {SECOND} [+]\n- {THIRD} [+]\n"
            "- It would take 45 minutes longer. [+]\n"
            "GAP: The sources don't name any risk."
        ),
        "Next step": f"1. {APPROVAL} {cite(draft, APPROVAL)}",
    }


def lines_of(draft: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        unit
        for section in draft["sections"]
        for block in section["blocks"]
        for unit in block["sentences"]
    ]


def named(draft: dict[str, Any], text: str) -> dict[str, Any]:
    return next(unit for unit in lines_of(draft) if text in unit["text"])
