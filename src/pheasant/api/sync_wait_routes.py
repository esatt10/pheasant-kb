"""Wait for a source's sync, over HTTP.

One router per plane, as `api/app.py`'s ceiling comment asks. The handler
parses the query and calls `services.sync_wait`; MCP's ``wait_for_sync`` calls
the same function. A sync handler, so the bounded wait runs on a worker thread
rather than on the event loop.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from pheasant.services import sync_wait, visibility


def register_sync_wait_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/sources/{source_name}/wait",
        description=(
            "Wait (up to 55 s) until nothing is outstanding for the source.\n"
            "\n"
            "``state`` is ``finished`` (``last_sync`` says how), ``running``,\n"
            "``queued`` or ``not_started``; call again while ``timed_out``."
        ),
    )
    def wait_for_sync(
        source_name: str,
        since: str | None = None,
        timeout_seconds: float = sync_wait.DEFAULT_WAIT_SECONDS,
    ) -> dict:
        """Wait (up to 55 s) until nothing is outstanding for the source.

        ``state`` is ``finished`` (``last_sync`` says how), ``running``,
        ``queued`` or ``not_started``; call again while ``timed_out``."""

        return sync_wait.wait_for_sync(
            services,
            sync_wait.WaitRequest(
                source_name=source_name, since=since, timeout_seconds=timeout_seconds
            ),
        )

    @app.get(
        "/visibility/wait",
        description=(
            "Wait (up to 55 s) until the write a token names is searchable.\n"
            "\n"
            "Pass the complete ``visibility.token`` unchanged. Call again while\n"
            "``timed_out``. A fleet report also requires its exact indexed page.\n"
            "Removal completes with ``state=removed`` and ``visible=false``.\n"
            "Failed and superseded operations stop the wait without success."
        ),
    )
    def wait_for_visible(
        token: str,
        timeout_seconds: float = visibility.DEFAULT_WAIT_SECONDS,
    ) -> dict:
        """Wait (up to 55 s) until the write a token names is searchable.

        Pass the complete ``visibility.token`` unchanged. Call again while
        ``timed_out``. A fleet report also requires its exact indexed page.
        Removal completes with ``state=removed`` and ``visible=false``.
        Failed and superseded operations stop the wait without success."""

        return visibility.wait_for_visible(services, token, timeout_seconds=timeout_seconds)
