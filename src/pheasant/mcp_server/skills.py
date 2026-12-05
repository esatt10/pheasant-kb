"""How-to guides served to MCP clients as ``skill://`` resources.

Long guidance used to live in tool descriptions, which every client pays for
on every connection whether or not it ever uses the tool. A skill is read
once, when an agent needs it, and a client that does not understand the
skills convention still sees an ordinary resource it can read.

Core's skills are the repository's own (``.agents/skills/<name>/SKILL.md``),
served as ``skill://pheasant/<name>/SKILL.md``; the image copies that folder
beside ``src`` and a checkout already has it. An installed extension's are
its ``Extension.skills``, served as ``skill://<id>/<name>/SKILL.md`` from its
own package. Both are read once, at server start, and served byte for byte.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pheasant.extensions import installed_extensions

#: ``src/pheasant/mcp_server/skills.py`` -> the checkout (or ``/app`` in the
#: image, where ``src`` and ``.agents`` are copied side by side).
SKILLS_ROOT = Path(__file__).resolve().parents[3] / ".agents" / "skills"
CORE_OWNER = "pheasant"
MIME_TYPE = "text/markdown"
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


@dataclass(frozen=True)
class ServedSkill:
    owner: str
    name: str
    text: str

    @property
    def uri(self) -> str:
        return f"skill://{self.owner}/{self.name}/SKILL.md"

    @property
    def description(self) -> str:
        return frontmatter(self.text).get("description", "")


def frontmatter(text: str) -> dict[str, str]:
    """The ``key: value`` lines of a SKILL.md's frontmatter (single-line values)."""

    match = _FRONTMATTER.match(text)
    if not match:
        return {}
    fields = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() and not key.startswith((" ", "\t")):
            fields[key.strip()] = value.strip()
    return fields


def core_skills(root: Path = SKILLS_ROOT) -> list[ServedSkill]:
    if not root.is_dir():
        return []
    return [
        ServedSkill(CORE_OWNER, path.parent.name, path.read_text(encoding="utf-8"))
        for path in sorted(root.glob("*/SKILL.md"))
    ]


def extension_skills() -> list[ServedSkill]:
    return [
        ServedSkill(extension.id, skill.name, skill.read())
        for extension in installed_extensions()
        for skill in extension.skills
    ]


def served_skills() -> list[ServedSkill]:
    return [*core_skills(), *extension_skills()]


def register_skills(mcp: Any, anticipated_resource: Callable[[Any], Any]) -> list[ServedSkill]:
    """Register every skill as a static resource; return what was served."""

    skills = served_skills()
    for skill in skills:
        mcp.resource(
            skill.uri,
            name=f"{skill.owner}/{skill.name}",
            description=skill.description or None,
            mime_type=MIME_TYPE,
        )(anticipated_resource(_reader(skill.text)))
    return skills


def _reader(text: str) -> Callable[[], str]:
    def skill_resource() -> str:
        return text

    return skill_resource
