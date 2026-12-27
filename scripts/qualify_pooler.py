from __future__ import annotations

import argparse
import json
import random
import threading
import time
import uuid
from collections import Counter
from urllib.parse import urlsplit, urlunsplit

from pheasant.deployment.compatibility import session_kept
from pheasant.persistence import pg_driver, workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from pheasant.request_budget import activate

NOW = "2026-12-26T00:00:00Z"
COMPANIES = ("acme", "bravo", "cedar")
THREADS = 6


def named(dsn: str, database: str) -> str:
    return urlunsplit(urlsplit(dsn)._replace(path=f"/{database}"))


def prepare(dsn: str) -> None:
    workspace_scope.configure("region", enforced=True)
    store = StateStore(backend=PostgresBackend(dsn, pool_size=2), lexical_index="pg_textsearch")
    store.migrate()
    with workspace_scope.pool(), workspace_scope.system():
        for company in COMPANIES:
            store.execute(
                "INSERT INTO workspaces(workspace_id,name,status,is_default,created_at) "
                "VALUES(?,?,'active',0,?)",
                (company, company, NOW),
            )
            store.execute(
                "INSERT INTO knowledge_base_lifecycle(kb_id,kind,status,visibility,created_at,"
                "updated_at,workspace_id) VALUES(?,'pooled','active','everyone',?,?,?)",
                (company, NOW, NOW, company),
            )
            source = f"{company}~docs"
            store.upsert_knowledge_base(company, company, None, "drill", NOW)
            store.upsert_source(source, company, source, "folder", "/w", True, {})
        workspace_rls.ensure_partitions(store)
    store.close()


def drill(dsn: str, seconds: float) -> dict:
    store = StateStore(backend=PostgresBackend(dsn, pool_size=THREADS))
    seen: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    lock = threading.Lock()
    until = time.monotonic() + seconds

    def note(counter: Counter[str], key: str) -> None:
        with lock:
            counter[key] += 1

    def work(number: int) -> None:
        pick = random.Random(number)
        while time.monotonic() < until:
            company = pick.choice(COMPANIES)
            try:
                with workspace_scope.bind(company):
                    if pick.random() < 0.1:
                        try:
                            with activate(time.monotonic() + 0.05):
                                store.rows("SELECT pg_sleep(1)")
                        except Exception:  # noqa: BLE001 - the deadline is the point
                            note(seen, "timed out as asked")
                    rows = store.rows("SELECT id FROM sources")
                    ids = {str(row["id"]) for row in rows}
                    limit = store.rows("SELECT current_setting('statement_timeout') AS t")
                    note(seen, "reads")
                    if ids != {f"{company}~docs"}:
                        note(failures, "another company's rows, or none")
                    if limit[0]["t"] != "0":
                        note(failures, "a time limit left on a later request")
            except Exception as exc:  # noqa: BLE001 - counted, never hidden
                note(failures, f"{type(exc).__name__}: {str(exc)[:90]}")

    threads = [threading.Thread(target=work, args=(number,)) for number in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    store.close()
    return {"counts": dict(seen), "failures": dict(failures)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--direct", required=True)
    parser.add_argument("--pooled", required=True)
    parser.add_argument("--seconds", type=float, default=10.0)
    args = parser.parse_args()
    database = f"pheasant_pool_{uuid.uuid4().hex[:10]}"
    with pg_driver.connect(args.direct, autocommit=True, scoped=False) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')
    try:
        prepare(named(args.direct, database))
        probe = session_kept(named(args.pooled, database))
        report = {"session": probe.found, "supported": probe.status == "ok"}
        report |= drill(named(args.pooled, database), args.seconds)
        report["passed"] = report["supported"] and not report["failures"]
    finally:
        with pg_driver.connect(args.direct, autocommit=True, scoped=False) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
