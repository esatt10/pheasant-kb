from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from pheasant.ingestion.landing import (
    StoredUpload,
    check_submission_bytes,
    safe_filename,  # noqa: F401 - re-exported
    safe_relative_path,
    store_upload,
    upload_root,
)
from pheasant.telemetry.interactions import inject_traceparent, note_internal_hop

LANDING_PATH = "/internal/ingestion/land"


class LandingServiceError(RuntimeError): ...


@dataclass(frozen=True)
class LandingPlacement:
    directory: str
    stored: StoredUpload


class LocalLandingZone:
    def __init__(self, state_path: Path | str) -> None:
        self.state_path = Path(state_path)

    def directory(self, source_name: str) -> str:
        return str(upload_root(self.state_path, source_name))

    def write(
        self,
        source_name: str,
        relative_path: str,
        data: bytes,
        *,
        unique: bool,
        max_bytes: int | None = None,
    ) -> LandingPlacement:
        root = upload_root(self.state_path, source_name)
        if unique:
            return LandingPlacement(
                directory=str(root),
                stored=store_upload(root, relative_path, data, max_bytes=max_bytes),
            )
        check_submission_bytes(relative_path, data, max_bytes)
        relative = _sanitised_relative(relative_path)
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return LandingPlacement(
            directory=str(root),
            stored=StoredUpload(filename=target.name, path=str(target), size_bytes=len(data)),
        )


class RemoteLandingZone:
    def __init__(self, client: LandingServiceClient) -> None:
        self.client = client

    def directory(self, source_name: str) -> str:
        return str(self.client.resolve(source_name))

    def write(
        self,
        source_name: str,
        relative_path: str,
        data: bytes,
        *,
        unique: bool,
        max_bytes: int | None = None,
    ) -> LandingPlacement:
        check_submission_bytes(relative_path, data, max_bytes)
        payload = self.client.land(source_name, relative_path, data, unique=unique)
        return LandingPlacement(
            directory=str(payload["directory"]),
            stored=StoredUpload(
                filename=str(payload["filename"]),
                path=str(payload["path"]),
                size_bytes=int(payload["size_bytes"]),
                unchanged=bool(payload.get("unchanged", False)),
            ),
        )


class LandingServiceClient:
    def __init__(
        self,
        base_url: str,
        token_env: str,
        timeout_seconds: float = 120.0,
        retries: int = 1,
        identity: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_env = token_env
        self.identity = identity
        self.timeout = max(0.1, float(timeout_seconds))
        self.retries = max(0, int(retries))
        self._opener = build_opener(ProxyHandler({}))

    def _token(self) -> str:
        from pheasant.security.service_auth import outbound_token

        token = outbound_token(self.token_env, self.identity)
        if not token:
            raise LandingServiceError(
                f"The landing service requires a token in environment variable {self.token_env!r}"
            )
        return token

    def resolve(self, source_name: str) -> str:
        return str(self._call("GET", source_name, None, None)["directory"])

    def land(
        self, source_name: str, relative_path: str, data: bytes, *, unique: bool
    ) -> dict[str, Any]:
        return self._call("POST", source_name, relative_path, data, unique=unique)

    def _call(
        self,
        method: str,
        source_name: str,
        relative_path: str | None,
        data: bytes | None,
        *,
        unique: bool = False,
    ) -> dict[str, Any]:
        query = f"source_name={quote(source_name, safe='')}"
        if relative_path is not None:
            query += f"&relative_path={quote(relative_path, safe='')}"
            query += f"&unique={'true' if unique else 'false'}"
        target = f"{self.base_url}{LANDING_PATH}?{query}"
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            headers = {
                "Authorization": f"Bearer {self._token()}",
                "Content-Type": "application/octet-stream",
                "Accept": "application/json",
            }
            inject_traceparent(headers)
            headers["X-Pheasant-Modality"] = "internal"
            request = Request(target, data=data, method=method, headers=headers)
            ticked = time.perf_counter()
            status: int | None = None
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    status = response.status
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict) or "directory" not in payload:
                    raise LandingServiceError("landing service returned an invalid response")
                return payload
            except HTTPError as exc:
                detail = _http_detail(exc)
                status = exc.code
                if 400 <= exc.code < 500:
                    raise LandingServiceError(detail or exc.reason) from exc
                last = exc
            except (OSError, TimeoutError, URLError, json.JSONDecodeError) as exc:
                last = exc
            finally:
                note_internal_hop("landing:land", status, (time.perf_counter() - ticked) * 1000.0)
            if attempt < self.retries:
                time.sleep(0.05 * (attempt + 1))
        raise LandingServiceError(
            f"landing service at {self.base_url!r} could not store {relative_path!r}: {last}"
        ) from last


def _http_detail(exc: HTTPError) -> str | None:
    try:
        return json.loads(exc.read().decode("utf-8")).get("detail")
    except Exception:  # pragma: no cover - malformed upstream response
        return None


def _sanitised_relative(raw: str) -> str:
    raw_parts = str(raw or "").replace("\\", "/").split("/")
    if not [part for part in raw_parts if part not in ("", ".", "..")]:
        raise ValueError("A submitted item needs a relative path")
    return safe_relative_path(raw, fallback="item")


def landing_zone_for_config(
    config: Any,
    *,
    force_local: bool = False,
) -> LocalLandingZone | RemoteLandingZone:
    settings = getattr(config, "ingestion", None)
    url = str(getattr(settings, "landing_service_url", "") or "").strip()
    state_path = Path(getattr(getattr(config, "pheasant", None), "state_path", ".") or ".")
    if force_local or not url:
        return LocalLandingZone(state_path)
    return RemoteLandingZone(
        LandingServiceClient(
            url,
            str(getattr(settings, "landing_service_token_env", "") or ""),
            float(getattr(settings, "landing_service_timeout_seconds", 120.0) or 120.0),
            identity=getattr(getattr(config, "security", None), "service_identity", None),
        )
    )


__all__ = [
    "LANDING_PATH",
    "LandingPlacement",
    "LandingServiceClient",
    "LandingServiceError",
    "LocalLandingZone",
    "RemoteLandingZone",
    "landing_zone_for_config",
]
