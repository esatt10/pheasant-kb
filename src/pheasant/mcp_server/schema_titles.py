"""List tool input schemas without the titles Pydantic generates.

Pydantic gives every property and every model a ``title`` made from its name
(``"Knowledge Base"`` for ``knowledge_base``, ``"RunRequest"`` for the
model). They repeat the key beside them, tell a model nothing it was not
already reading, and were 29 KB of the 108 KB of input schemas in
``tools/list`` with both extensions installed -- the extensions' cost is in
their nested models, not their prose. Every client pays for that on every
connection, so ``tools/list`` sends the schemas without them.

Only ``tools/list`` changes. Arguments are still validated against the tool
as registered, where a title has no effect on what is accepted, and a
property that is itself *named* ``title`` is a key of ``properties`` and is
kept. Values that are data rather than schema (``default``, ``const``,
``enum``, ``examples``) are copied untouched, so a default object carrying a
``title`` keeps it.
"""

from __future__ import annotations

from typing import Any

#: Keys whose value is data, not a schema: never rewritten.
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
            # Property *names* are data: one named "title" stays.
            result[key] = {name: without_generated_titles(sub) for name, sub in value.items()}
        else:
            result[key] = without_generated_titles(value)
    return result


def list_without_generated_titles(mcp: Any) -> None:
    """Wrap ``mcp.list_tools`` so each schema is sent without generated titles.

    Tools are fixed once the server is built, so each schema is rewritten
    once and the result kept, keyed by the tool's name.
    """

    listed = mcp.list_tools
    rewritten: dict[str, Any] = {}

    async def list_tools() -> list[Any]:
        tools = await listed()
        result = []
        for tool in tools:
            schema = rewritten.get(tool.name)
            if schema is None:
                schema = rewritten[tool.name] = without_generated_titles(tool.input_schema)
            result.append(tool.model_copy(update={"input_schema": schema}))
        return result

    mcp.list_tools = list_tools
