from __future__ import annotations

import os
from typing import Any

DEFAULT_DSN_ENV = "PHEASANT_DATABASE_URL"


class DsnUnavailable(RuntimeError): ...


def resolve_dsn(storage: Any) -> str:
    name = str(getattr(storage, "dsn_env", "") or DEFAULT_DSN_ENV)
    value = os.environ.get(name, "").strip()
    if not value:
        raise DsnUnavailable(
            f"storage.backend is 'postgres' but environment variable {name!r} is empty "
            "or unset. Set it to a libpq connection string, e.g. "
            "postgresql://user:password@host:5432/pheasant. Postgres is the default "
            "because pheasant-kb's configuration is (docs/pheasant-kb/); to run on "
            "SQLite in one process instead, set PHEASANT_DEFAULTS=standalone or "
            "pheasant.defaults: standalone."
        )
    return value


def redact_dsn(dsn: str) -> str:
    if "://" not in dsn:
        return "***"
    scheme, _, rest = dsn.partition("://")
    if "@" not in rest:
        return f"{scheme}://{rest}"
    credentials, _, host = rest.rpartition("@")
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}" if user else f"{scheme}://***@{host}"
