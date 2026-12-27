from __future__ import annotations

import argparse
import os
import re
import sys
import time

DEFAULT_DSN_ENV = "PHEASANT_DATABASE_URL"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")


def _dsn(name: str) -> str:
    dsn = os.environ.get(name, "").strip()
    if not dsn:
        raise SystemExit(f"{name} is not set")
    return dsn


def wait(
    dsn: str, *, timeout: float = 0.0, interval: float = 2.0, connect_timeout: float = 5.0
) -> bool:
    from pheasant.persistence.pg_driver import connect

    started = time.monotonic()
    while True:
        try:
            connect(dsn, connect_timeout=connect_timeout, autocommit=True).close()
            return True
        except Exception:  # noqa: BLE001 - any failure is "not yet"
            pass
        if timeout and time.monotonic() - started >= timeout:
            return False
        time.sleep(interval)


def ensure(dsn: str, names: list[str]) -> list[str]:
    from pheasant.persistence import pg_driver

    bad = [name for name in names if not _NAME.fullmatch(name)]
    if bad:
        raise ValueError(f"not a database name: {', '.join(bad)}")
    created: list[str] = []
    with pg_driver.connect(dsn, autocommit=True, connect_timeout=5) as conn:
        for name in names:
            if conn.execute("SELECT 1 FROM pg_database WHERE datname = $1", (name,)).rows:
                continue
            try:
                conn.execute_script(f'CREATE DATABASE "{name}"')
                created.append(name)
            except pg_driver.Error as exc:
                if exc.sqlstate != "42P04":
                    raise
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pheasant.deployment.database")
    commands = parser.add_subparsers(dest="command", required=True)
    waiting = commands.add_parser("wait", help="wait until the database accepts a login")
    waiting.add_argument("--dsn-env", default=DEFAULT_DSN_ENV)
    waiting.add_argument("--timeout", type=float, default=0.0, help="seconds; 0 waits forever")
    waiting.add_argument("--interval", type=float, default=2.0)
    waiting.add_argument("--connect-timeout", type=float, default=5.0)
    ensuring = commands.add_parser("ensure", help="create databases that do not exist")
    ensuring.add_argument("--dsn-env", default=DEFAULT_DSN_ENV)
    ensuring.add_argument("databases", nargs="+")
    from pheasant.deployment import schema_commands

    for name, about in (
        ("migrate", "bring the tables up to this version with the migration login"),
        ("grant-runtime", "give a login the least it needs to run pheasant"),
        ("add-company", "make a company's place in the word index"),
    ):
        command = commands.add_parser(name, help=about)
        command.add_argument("--dsn-env", default=schema_commands.MIGRATION_DSN_ENV)
        command.add_argument(
            "--config", default=os.environ.get("PHEASANT_CONFIG", "/config/pheasant.yaml")
        )
        command.add_argument(
            "--lock-timeout", type=float, default=10.0, help="seconds to wait for a table in use"
        )
        if name == "grant-runtime":
            command.add_argument("role")
        if name == "add-company":
            command.add_argument("company")
    args = parser.parse_args(argv)
    if args.command in {"migrate", "grant-runtime", "add-company"}:
        try:
            return schema_commands.run(args, _dsn(args.dsn_env))
        except Exception as exc:  # noqa: BLE001 - a deployment step reads this line
            print(f"pheasant: {args.command} failed: {exc}", file=sys.stderr)
            return 1
    if args.command == "wait":
        ok = wait(
            _dsn(args.dsn_env),
            timeout=args.timeout,
            interval=args.interval,
            connect_timeout=args.connect_timeout,
        )
        return 0 if ok else 1
    try:
        created = ensure(_dsn(args.dsn_env), list(args.databases))
    except ValueError as exc:
        print(f"pheasant: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - the caller's loop retries
        print(f"pheasant: could not ensure databases: {exc}", file=sys.stderr)
        return 1
    for name in created:
        print(f"pheasant: created database {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
