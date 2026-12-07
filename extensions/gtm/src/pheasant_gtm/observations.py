"""Point-in-time page evidence: every admitted page version, kept after it changes or goes.

A refresh replaces a company's snapshot, and the snapshot is what the catalog
lists, so a job posting the publisher deleted (or a page it rewrote) used to
leave the index on the next sync. What a page said when it was read is still
a fact about that moment, so each admitted version is a row keyed by URL and
content sha256, with when it was first and last seen.

A recheck is cheap because the sha is the identity: the same bytes only move
``last_seen``. A version leaves ``live`` for one of three stated reasons, and
none of them is inferred from absence alone:

- ``superseded``: the URL was read again and its content changed;
- ``gone``: the URL was requested and answered 404/410;
- ``unconfirmed``: this refresh did not request the URL (budget, sitemap no
  longer lists it). The version stays as it was last seen.

Versions that are not the current snapshot's page are listed under
``<company>/history/`` with their dates, so the indexer keeps them searchable
instead of pruning them.
"""

from __future__ import annotations

import datetime as _dt
import re
from hashlib import sha256
from urllib.parse import urlsplit

from pheasant.sync.connectors import ConnectorItem

STATUSES = ("live", "superseded", "gone", "unconfirmed")
_GONE_OUTCOMES = {"posting gone"}


def _gone_urls(run_tasks: list[dict], exceptions: list[dict]) -> set[str]:
    gone = {task["url"] for task in run_tasks if task.get("outcome") in _GONE_OUTCOMES}
    gone.update(
        row["target"]
        for row in exceptions
        if row.get("stage") == "fetch"
        and row.get("target")
        and (row.get("status") in {404, 410} or row.get("reason") in {"HTTP 404", "HTTP 410"})
    )
    return gone


def record(
    state,
    source: str,
    company: str,
    report: dict,
    pages: dict,
    tasks: list[dict],
    now: float,
) -> dict:
    """Fold one completed refresh into the ledger. Idempotent for the same inputs."""
    meta = {row["url"]: row for row in report.get("source_outcomes", [])}
    seen: dict[str, str] = {}
    for page in pages.values():
        url, digest = page["url"], page["sha256"]
        seen[url] = digest
        row = meta.get(url, {})
        state.execute(
            "INSERT INTO gtm_observations(source_id,company_id,url,content_sha256,kind,title,"
            "published,expires,job_id,text,first_seen,last_seen,checked_at,status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'live') "
            "ON CONFLICT(source_id,company_id,url,content_sha256) DO UPDATE SET "
            "last_seen=GREATEST(gtm_observations.last_seen,excluded.last_seen),"
            "checked_at=excluded.checked_at,status='live',ended_at=NULL,end_reason=NULL",
            (
                source,
                company,
                url,
                digest,
                row.get("kind"),
                row.get("title"),
                row.get("published"),
                row.get("expires"),
                row.get("job_id"),
                page["text"],
                now,
                now,
                now,
            ),
        )
    gone = _gone_urls(tasks, report.get("exceptions", []))
    counts = {"live": len(seen), "superseded": 0, "gone": 0, "unconfirmed": 0}
    for row in state.rows(
        "SELECT url,content_sha256 FROM gtm_observations WHERE source_id=? AND company_id=? "
        "AND status IN ('live','unconfirmed')",
        (source, company),
    ):
        url, digest = row["url"], row["content_sha256"]
        if seen.get(url) == digest:
            continue
        if url in seen:
            status, reason, ended = "superseded", "content changed", now
        elif url in gone:
            status, reason, ended = "gone", "publisher answered 404/410", now
        else:
            status, reason, ended = "unconfirmed", None, None
        counts[status] += 1
        state.execute(
            "UPDATE gtm_observations SET status=?,end_reason=?,ended_at=?,checked_at=? "
            "WHERE source_id=? AND company_id=? AND url=? AND content_sha256=?",
            (status, reason, ended, now, source, company, url, digest),
        )
    return counts


def history(state, source: str) -> dict[str, list[dict]]:
    """Every version that is not its company's current page, by company."""
    rows = state.rows(
        "SELECT o.company_id,o.url,o.content_sha256,o.kind,o.title,o.published,o.expires,"
        "o.job_id,o.first_seen,o.last_seen,o.status,o.ended_at,o.end_reason "
        "FROM gtm_observations o WHERE o.source_id=? AND o.status<>'live' "
        "ORDER BY o.company_id,o.url,o.first_seen",
        (source,),
    )
    result: dict[str, list[dict]] = {}
    for row in rows:
        result.setdefault(row["company_id"], []).append(dict(row))
    return result


def _day(stamp: float | None) -> str:
    if stamp is None:
        return ""
    return _dt.datetime.fromtimestamp(stamp, _dt.UTC).date().isoformat()


def render(row: dict, text: str) -> str:
    status = row["status"]
    lines = [
        f"# Archived observation: {row.get('title') or row['url']}",
        "",
        f"- Source URL: {row['url']}",
        f"- Content sha256: {row['content_sha256']}",
        f"- First seen: {_day(row['first_seen'])}",
        f"- Last seen: {_day(row['last_seen'])}",
    ]
    if status == "gone":
        lines.append(
            f"- Status: removed by the publisher ({row['end_reason']}) on {_day(row['ended_at'])}"
        )
    elif status == "superseded":
        lines.append(f"- Status: replaced by newer content on {_day(row['ended_at'])}")
    else:
        lines.append("- Status: not rechecked since it was last seen")
    labels = (("kind", "Kind"), ("published", "Published"), ("expires", "Expires"))
    for key, label in (*labels, ("job_id", "Job ID")):
        if row.get(key):
            lines.append(f"- {label}: {row[key]}")
    lines += [
        "",
        "This page version was valid when it was last seen. It is kept as point-in-time "
        "evidence and does not describe the company's current state.",
        "",
        text,
    ]
    return "\n".join(lines) + "\n"


def items(rows: list[dict], source: str, company: str | None) -> list[ConnectorItem]:
    directory = f"{company}/history" if company else "history"
    result = []
    for row in rows:
        url, digest = row["url"], row["content_sha256"]
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", urlsplit(url).path.strip("/")).strip("-")
        slug = slug[:50].lower() or "home"
        ref = sha256(f"{url}\n{digest}".encode()).hexdigest()[:24]
        # The listed sha covers the status line, so a version re-indexes only
        # when what the reader is told about it changes.
        marker = sha256(
            "|".join(
                str(row.get(key)) for key in ("status", "last_seen", "ended_at", "end_reason")
            ).encode()
        ).hexdigest()
        result.append(
            ConnectorItem(
                identity=f"gtm:{source}:{directory}:{ref}",
                relative_path=f"{directory}/{slug}-{ref}.md",
                uri=url,
                mime_type="text/markdown",
                sha256=sha256(f"{digest}:{marker}".encode()).hexdigest(),
                metadata={"company_id": company, "observation": [url, digest]},
            )
        )
    return result


def read(state, source: str, company: str, url: str, digest: str) -> str:
    rows = state.rows(
        "SELECT company_id,url,content_sha256,kind,title,published,expires,job_id,text,"
        "first_seen,last_seen,status,ended_at,end_reason FROM gtm_observations "
        "WHERE source_id=? AND company_id=? AND url=? AND content_sha256=?",
        (source, company, url, digest),
    )
    if not rows:
        raise ValueError("GTM observation is no longer recorded")
    row = dict(rows[0])
    return render(row, row.pop("text"))


def summary(state, source: str, company: str) -> list[dict]:
    """The ledger for an evidence download, without page text."""
    return [
        dict(row)
        for row in state.rows(
            "SELECT url,content_sha256,kind,title,published,expires,job_id,first_seen,"
            "last_seen,checked_at,status,ended_at,end_reason FROM gtm_observations "
            "WHERE source_id=? AND company_id=? ORDER BY url,first_seen",
            (source, company),
        )
    ]
