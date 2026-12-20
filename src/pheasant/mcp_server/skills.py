from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pheasant.extensions import installed_extensions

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
