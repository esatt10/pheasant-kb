from __future__ import annotations

from pheasant.persistence.pg_dsn import (
    KEEPALIVE_COUNT,
    KEEPALIVE_IDLE_SECONDS,
    KEEPALIVE_INTERVAL_SECONDS,
)
from pheasant.persistence.pg_pool import IDLE_CHECK_SECONDS

__all__ = ["IDLE_CHECK_SECONDS", "TCP_KEEPALIVES", "is_disconnect", "is_pool_timeout"]

TCP_KEEPALIVES = {
    "keepalives": 1,
    "keepalives_idle": KEEPALIVE_IDLE_SECONDS,
    "keepalives_interval": KEEPALIVE_INTERVAL_SECONDS,
    "keepalives_count": KEEPALIVE_COUNT,
}


def is_disconnect(exc: BaseException) -> bool:
    from pheasant.persistence import pg_driver

    if isinstance(exc, pg_driver.Error):
        error: BaseException = exc
    elif type(exc).__module__.startswith("pg8000"):
        error = pg_driver.translate_error(exc)
    else:
        return False
    if not isinstance(error, pg_driver.OperationalError) or isinstance(
        error, (pg_driver.PoolTimeout, pg_driver.QueryCanceled)
    ):
        return False
    sqlstate = str(error.sqlstate or "")
    return not sqlstate or sqlstate.startswith(("57P", "08"))


def is_pool_timeout(exc: BaseException) -> bool:
    from pheasant.persistence import pg_driver

    return isinstance(exc, pg_driver.PoolTimeout)
