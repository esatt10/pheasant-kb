from __future__ import annotations

from pathlib import Path
from typing import Any

from pheasant.packs import probe, versions
from pheasant.packs.connector import model_of
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

INDEXES = ("region", "pack")


def runnable(
    context: ServiceContext, manifest: dict[str, Any], folder: Path, digest: str, mine: bool
) -> dict[str, Any] | None:
    from pheasant.search import embedding_selection, pack_index
    from pheasant.services import pack_open

    ours = context.config.search.embeddings
    for space in manifest["spaces"]:
        for entry in embedding_selection.catalog(context.config):
            if str(entry.model) != str(space.get("model")):
                continue
            settings = {
                "provider": entry.provider,
                "model": entry.model,
                "dimensions": entry.dimensions or space.get("dimensions"),
                "base_url": entry.base_url or ours.base_url,
                "api_key_env": entry.api_key_env or ours.api_key_env,
            }
            try:
                embedder = pack_index.embedder(settings)
                if not probe.matches(space.get("probe"), probe.measure(embedder)):
                    continue
            except ValueError:
                continue
            if mine or pack_open.sample_matches(
                embedder, folder, manifest, digest, space.get("layer")
            ):
                return {
                    "own_model": settings,
                    "own_layer": int(space["layer"]),
                    "own_width": int(space["dimensions"]),
                }
    return None


def choice(
    context: ServiceContext,
    manifest: dict[str, Any],
    folder: Path,
    digest: str,
    index: str,
    mine: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from pheasant.services import pack_open

    if index not in INDEXES:
        raise InvalidRequest(f"index is one of {', '.join(INDEXES)}")
    here = {**manifest, "spaces": versions.spaces_of(folder, manifest)}
    own = runnable(context, here, folder, digest, mine) if index == "pack" else None
    check = pack_open._model_check(context, here)
    if check["match"] and not mine:
        embedder = pack_open._embedder(context)
        if not pack_open.sample_matches(embedder, folder, here, digest, check["layer"]):
            check.update(match=False, layer=None, to_embed=check["passages"])
    if own:
        check = {**check, "to_embed": 0, "cost_usd": 0.0}
    return {
        "index": "pack" if own else "region",
        "wanted_index": index,
        "own_model": None,
        "own_layer": None,
        "own_width": None,
        **(own or {}),
        "model_usable": check["usable"],
        "vector_layer": check["layer"],
        "vectors_checked_with": model_of(context.config.search.embeddings)
        if check["match"]
        else None,
        "to_embed": check["to_embed"],
    }, check
