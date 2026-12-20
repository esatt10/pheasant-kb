from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_SUBJECT = "pheasant.graph.committed"


def subject_for(base: str, kb_id: str) -> str:
    safe = "".join(character if character.isalnum() else "-" for character in str(kb_id))
    return f"{(base or DEFAULT_SUBJECT).rstrip('.')}.{safe or 'default'}"


class GraphCommitNotifier:
    enabled = False

    def publish(self, kb_id: str, record: dict[str, Any]) -> bool:
        return False

    def subscribe(self, kb_id: str, handler: Callable[[], None]) -> bool:
        return False

    def close(self) -> None:
        return None


class NatsGraphNotifier(GraphCommitNotifier):
    enabled = True

    def __init__(
        self,
        servers: list[str],
        *,
        subject: str = DEFAULT_SUBJECT,
        connect_timeout: float = 5.0,
    ) -> None:
        try:
            import nats  # noqa: F401
        except ImportError as exc:  # pragma: no cover - guarded by the factory
            raise RuntimeError(
                "graph commit events need the [queue] extra: pip install 'pheasant[queue]'"
            ) from exc
        self.servers = list(servers)
        self.subject = subject
        self.connect_timeout = float(connect_timeout)
        self._loop: Any = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._lock = threading.RLock()

    def _run(self, coroutine: Any) -> Any:
        import asyncio

        with self._lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(
                    target=self._loop.run_forever,
                    name="pheasant-graph-events-loop",
                    daemon=True,
                )
                self._thread.start()
            loop = self._loop
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result()

    def _connect(self) -> Any:
        with self._lock:
            if self._client is not None and getattr(self._client, "is_connected", False):
                return self._client

            async def setup() -> Any:
                import nats

                return await nats.connect(
                    servers=self.servers, connect_timeout=self.connect_timeout
                )

            self._client = self._run(setup())
            return self._client

    def publish(self, kb_id: str, record: dict[str, Any]) -> bool:
        body = json.dumps({"kb_id": kb_id, **record}, sort_keys=True, default=str)

        async def send(client: Any) -> None:
            await client.publish(subject_for(self.subject, kb_id), body.encode("utf-8"))

        try:
            self._run(send(self._connect()))
        except Exception:  # noqa: BLE001 - a commit is already durable on disk
            logger.warning("Could not announce the graph generation", exc_info=True)
            return False
        return True

    def subscribe(self, kb_id: str, handler: Callable[[], None]) -> bool:
        async def on_message(_message: Any) -> None:
            try:
                handler()
            except Exception:  # noqa: BLE001 - a bad handler must not kill the client
                logger.warning("A graph-commit handler raised", exc_info=True)

        async def listen(client: Any) -> None:
            await client.subscribe(subject_for(self.subject, kb_id), cb=on_message)

        try:
            self._run(listen(self._connect()))
        except Exception:  # noqa: BLE001 - the poll is the backstop
            logger.warning(
                "Could not subscribe to graph commit events; falling back to polling only",
                exc_info=True,
            )
            return False
        return True

    def close(self) -> None:
        with self._lock:
            client, self._client = self._client, None
            loop, self._loop = self._loop, None
        if client is not None and loop is not None:
            try:
                import asyncio

                asyncio.run_coroutine_threadsafe(client.drain(), loop).result(timeout=5)
            except Exception:  # noqa: BLE001 - shutdown must not raise
                logger.debug("graph event client did not drain cleanly", exc_info=True)
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)


NULL_NOTIFIER = GraphCommitNotifier()


def notifier_from_config(config: Any) -> GraphCommitNotifier:
    settings = getattr(getattr(config, "sync", None), "queue", None)
    if settings is None or not getattr(settings, "enabled", False):
        return NULL_NOTIFIER
    if str(getattr(settings, "backend", "nats") or "nats").lower() != "nats":
        return NULL_NOTIFIER
    try:
        return NatsGraphNotifier(
            list(getattr(settings, "nats_servers", None) or ["nats://127.0.0.1:4222"]),
            subject=str(getattr(settings, "nats_graph_subject", DEFAULT_SUBJECT)),
        )
    except RuntimeError:
        logger.warning("graph commit events are unavailable; polling only")
        return NULL_NOTIFIER
