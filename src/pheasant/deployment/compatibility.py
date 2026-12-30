from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

OK, WARN, FAIL = "ok", "warn", "fail"
POSTGRES_TESTED = ("17",)
TEXTSEARCH_TESTED = ("1.5.1",)
NATS_TESTED = ("2.10", "2.11")
SESSION_STEPS = 3


@dataclass(frozen=True)
class Finding:
    area: str
    name: str
    status: str
    found: str
    needs: str = ""


def _tested(found: str, known: tuple[str, ...]) -> str:
    return OK if any(found == one or found.startswith(f"{one}.") for one in known) else WARN


def session_kept(dsn: str, connect: Callable[..., Any] | None = None) -> Finding:
    from pheasant.persistence import pg_driver

    opened = connect or pg_driver.connect
    needs = "a direct connection or session pooling; transaction pooling is not supported"
    try:
        first = opened(dsn, autocommit=True, scoped=False)
    except pg_driver.Error as exc:
        return Finding("postgres", "session", FAIL, str(exc), needs)
    others: list[Any] = []
    try:
        mark = uuid.uuid4().hex
        first.execute("SELECT set_config('pheasant.probe', $1, false)", (mark,))
        backends = set()
        for _ in range(SESSION_STEPS):
            other = opened(dsn, scoped=False)
            others.append(other)
            seen = other.execute("SELECT current_setting('pheasant.probe', true) AS v").rows[0]
            if seen[0] == mark:
                return Finding(
                    "postgres", "session", FAIL, "one client's settings reached another", needs
                )
            row = first.execute(
                "SELECT current_setting('pheasant.probe', true) AS v, pg_backend_pid() AS pid"
            ).rows[0]
            backends.add(row[1])
            if row[0] != mark or len(backends) > 1:
                return Finding(
                    "postgres", "session", FAIL, "a session moved between server processes", needs
                )
    except pg_driver.Error as exc:
        return Finding("postgres", "session", FAIL, str(exc), needs)
    finally:
        for conn in (*others, first):
            try:
                conn.close()
            except Exception:  # noqa: BLE001, S110 - a probe leaves nothing to keep
                pass
    return Finding("postgres", "session", OK, "a session stays on one server process", needs)


def postgres(config: Any, dsn: str) -> list[Finding]:
    from pheasant.persistence import pg_driver

    needs = f"PostgreSQL {', '.join(POSTGRES_TESTED)}"
    try:
        conn = pg_driver.connect(dsn, autocommit=True, scoped=False)
    except pg_driver.Error as exc:
        return [session_kept(dsn), Finding("postgres", "connection", FAIL, str(exc), needs)]
    found: list[Finding] = []

    def one(sql: str, params: tuple[Any, ...] = ()) -> Any:
        rows = conn.execute(sql, params).rows
        return rows[0][0] if rows else None

    try:
        version = str(one("SELECT current_setting('server_version')")).split()[0]
        major = int(version.split(".")[0])
        status = FAIL if major < 17 else _tested(version, POSTGRES_TESTED)
        found.append(Finding("postgres", "version", status, version, needs))
        encoding = str(one("SELECT current_setting('server_encoding')"))
        found.append(
            Finding("postgres", "encoding", OK if encoding == "UTF8" else FAIL, encoding, "UTF8")
        )
        if config.storage.lexical_index == "pg_textsearch":
            preload = one("SELECT setting FROM pg_settings WHERE name='shared_preload_libraries'")
            loaded = preload is None or "pg_textsearch" in str(preload)
            held = one(
                "SELECT coalesce((SELECT extversion FROM pg_extension WHERE extname=$1), "
                "(SELECT default_version FROM pg_available_extensions WHERE name=$1))",
                ("pg_textsearch",),
            )
            status = FAIL if not held or not loaded else _tested(str(held), TEXTSEARCH_TESTED)
            words = f"{held or 'not installed'}{'' if loaded else ', not preloaded'}"
            found.append(
                Finding(
                    "postgres",
                    "pg_textsearch",
                    status,
                    words,
                    f"{', '.join(TEXTSEARCH_TESTED)} in shared_preload_libraries, or "
                    "storage.lexical_index: tsvector",
                )
            )
        found.append(session_kept(dsn))
        found.extend(_privileges(config, one))
    finally:
        conn.close()
    return found


def _privileges(config: Any, one: Callable[..., Any]) -> list[Finding]:
    found = []
    superuser = bool(one("SELECT rolsuper FROM pg_roles WHERE rolname=current_user"))
    creates = bool(one("SELECT has_schema_privilege(current_user, 'public', 'CREATE')"))
    who = str(one("SELECT current_user"))
    if config.storage.manage_schema:
        found.append(
            Finding(
                "postgres",
                "login",
                OK if creates else FAIL,
                f"{who}{', a superuser' if superuser else ''}, runs and migrates",
                "a login that can create tables, or storage.manage_schema: false",
            )
        )
    else:
        owns = int(
            one(
                "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner "
                "WHERE r.rolname=current_user AND c.relnamespace='public'::regnamespace"
            )
        )
        bypass = bool(one("SELECT rolbypassrls FROM pg_roles WHERE rolname=current_user"))
        narrow = not (superuser or creates or owns or bypass)
        found.append(
            Finding(
                "postgres",
                "login",
                OK if narrow else FAIL,
                f"{who} {'can change no table' if narrow else 'can change tables'}",
                "a runtime login from `database grant-runtime`",
            )
        )
    if config.storage.row_security:
        leakproof = bool(
            one(
                "SELECT bool_and(proleakproof) FROM pg_proc WHERE oid IN "
                "(to_regprocedure('ts_match_vq(tsvector,tsquery)'), "
                "to_regprocedure('ts_match_qv(tsquery,tsvector)'), "
                "to_regprocedure('public.pheasant_label_parts(text)'))"
            )
        )
        found.append(
            Finding(
                "postgres",
                "text match under row security",
                OK if leakproof else WARN,
                "indexed" if leakproof else "reads whole tables",
                "a superuser marks ts_match_vq, ts_match_qv, pheasant_label_parts LEAKPROOF",
            )
        )
    return found


async def _nats(servers: list[str]) -> dict[str, Any]:
    import nats

    async def quiet(_error: Exception) -> None:
        return None

    client = await nats.connect(
        servers, connect_timeout=5, allow_reconnect=False, max_reconnect_attempts=1, error_cb=quiet
    )
    try:
        held = client.connected_server_version
        info: dict[str, Any] = {"version": f"{held.major}.{held.minor}.{held.patch}"}
        try:
            account = await client.jetstream().account_info()
            info["store"] = int(getattr(account.limits, "max_storage", 0) or 0)
            info["jetstream"] = True
        except Exception:  # noqa: BLE001 - a broker without JetStream refuses this
            info["jetstream"] = False
        return info
    finally:
        await client.close()


def nats(servers: list[str]) -> list[Finding]:
    needs = f"NATS {', '.join(NATS_TESTED)} with JetStream"
    try:
        info = asyncio.run(asyncio.wait_for(_nats(servers), 15))
    except Exception as exc:  # noqa: BLE001 - reported as the finding
        return [Finding("nats", "connection", FAIL, str(exc) or type(exc).__name__, needs)]
    version = info["version"]
    parts = tuple(int(part) for part in version.split(".")[:2])
    found = [
        Finding(
            "nats",
            "version",
            FAIL if parts < (2, 10) else _tested(version, NATS_TESTED),
            version,
            needs,
        ),
        Finding(
            "nats", "jetstream", OK if info["jetstream"] else FAIL, str(info["jetstream"]), needs
        ),
        Finding(
            "nats",
            "one consumer per partition",
            OK,
            "pinned by the broker" if parts >= (2, 11) else "held by pheasant's fence alone",
            "2.11 or newer to pin at the broker",
        ),
    ]
    return found


def report(config: Any) -> dict[str, Any]:
    from pheasant.persistence.secrets import resolve_dsn

    found = postgres(config, resolve_dsn(config.storage))
    if config.sync.queue.enabled:
        found += nats(list(config.sync.queue.nats_servers))
    worst = FAIL if any(one.status == FAIL for one in found) else WARN
    if all(one.status == OK for one in found):
        worst = OK
    return {"status": worst, "findings": [asdict(one) for one in found]}


def main(argv: list[str] | None = None) -> int:
    from pheasant.config.loader import load_config

    parser = argparse.ArgumentParser(prog="python -m pheasant.deployment.compatibility")
    parser.add_argument(
        "--config", default=os.environ.get("PHEASANT_CONFIG", "/config/pheasant.yaml")
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = report(load_config(Path(args.config)))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for one in result["findings"]:
            tail = "" if one["status"] == OK else f"  (needs {one['needs']})"
            print(f"{one['status']:4} {one['area']}: {one['name']}: {one['found']}{tail}")
    print(f"pheasant: {result['status']}", file=sys.stderr)
    return 1 if result["status"] == FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
