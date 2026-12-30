from __future__ import annotations

from datetime import timedelta
from typing import Any

from pheasant.persistence import auth_tokens
from pheasant.services import ServiceContext, acting, kb_scope, media_view
from pheasant.services.errors import MediaNotFound

LINK = "media_play"
LASTS = timedelta(hours=4)
ENDED = "this address (it ended; open the recording again)"


def link(context: ServiceContext, request: media_view.PlaceRequest) -> dict[str, Any]:
    row = media_view.resolve(context, request)
    found = media_view.play(context, request)
    who = acting.remember(context, request.principal)
    ticket, held = auth_tokens.issue(
        context.state,
        kind=LINK,
        lifetime=LASTS,
        principal=who,
        data={
            "document": str(row["id"]),
            "kb": context.knowledge_base(request.knowledge_base),
        },
    )
    return {
        "url": f"/media/play-links/{ticket}",
        "expires_at": held["expires_at"],
        "mime_type": found["mime_type"],
    }


def open_link(context: ServiceContext, ticket: str) -> dict[str, Any]:
    from pheasant.services.region_controls import suspension

    held = auth_tokens.lookup(context.state, ticket, kinds=(LINK,))
    if held is None or suspension(context.config):
        raise MediaNotFound(ENDED)
    data, who = held["data"], str(held["principal"])
    try:
        with (
            kb_scope.bound_owner(context.state, str(data["kb"])),
            acting.as_person(context, who),
        ):
            return media_view.play(
                context,
                media_view.PlaceRequest(
                    document=str(data["document"]), principal=acting.asserted(who)
                ),
            )
    except acting.AccessLost as exc:
        raise MediaNotFound(ENDED) from exc
