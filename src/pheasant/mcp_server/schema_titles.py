from __future__ import annotations

import inspect
from typing import Any

_DATA_KEYS = frozenset({"default", "const", "enum", "examples"})


def without_generated_titles(schema: Any) -> Any:
    if isinstance(schema, list):
        return [without_generated_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key in _DATA_KEYS:
            result[key] = value
        elif key == "properties" and isinstance(value, dict):
            result[key] = {name: without_generated_titles(sub) for name, sub in value.items()}
        else:
            result[key] = without_generated_titles(value)
    return result


def list_without_generated_titles(mcp: Any) -> None:
    listed = mcp.list_tools
    rewritten: dict[str, dict[str, Any]] = {}

    async def list_tools() -> list[Any]:
        tools = await listed()
        result = []
        for tool in tools:
            update = rewritten.get(tool.name)
            if update is None:
                update = {"input_schema": without_generated_titles(tool.input_schema)}
                if tool.description:
                    update["description"] = inspect.cleandoc(tool.description)
                rewritten[tool.name] = update
            result.append(tool.model_copy(update=update))
        return result

    mcp.list_tools = list_tools
