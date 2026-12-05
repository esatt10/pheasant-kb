"""List tool input schemas without the titles Pydantic generates.

Pydantic gives every property and every model a ``title`` made from its name
(``"Knowledge Base"`` for ``knowledge_base``, ``"RunRequest"`` for the
model). They repeat the key beside them, tell a model nothing it was not
already reading, and were 29 KB of the 108 KB of input schemas in
``tools/list`` with both extensions installed -- the extensions' cost is in
their nested models, not their prose. Every client pays for that on every
connection, so ``tools/list`` sends the schemas without them.

Descriptions are sent as ``inspect.cleandoc`` gives them. A tool's
description is its docstring, and before Python 3.13 the compiler keeps a
docstring's indentation, so on 3.11 and 3.12 -- the image runs 3.12 -- every
continuation line went out with eight spaces in front of it: about 6% of
core's ``tools/list``, and a listing whose size depended on the interpreter.

Only ``tools/list`` changes. Arguments are still validated against the tool
as registered, where a title has no effect on what is accepted, and a
property that is itself *named* ``title`` is a key of ``properties`` and is
kept. Values that are data rather than schema (``default``, ``const``,
``enum``, ``examples``) are copied untouched, so a default object carrying a
``title`` keeps it.
"""

from __future__ import annotations

import inspect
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
    """Wrap ``mcp.list_tools``: schemas without generated titles, descriptions dedented.

    Tools are fixed once the server is built, so each tool is rewritten once
    and the result kept, keyed by its name.
    """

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
