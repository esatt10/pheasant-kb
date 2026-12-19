"""Bounded Builder question listing from current, span-verified PostgreSQL rows."""

from __future__ import annotations

import json
from typing import Any

from pheasant.companion_rules import VERSION


def page(
    state: Any,
    documents: list[dict],
    needle: str,
    limit: int,
    offset: int,
    *,
    fingerprint_only: bool = False,
) -> dict:
    """Return only one result page; check every citation in PostgreSQL before counting it."""
    # Each path is already selected by the caller's current access scope.
    paths = []
    for doc in documents:
        permitted = doc.get("permitted_paths", [doc])
        if not permitted or not all(path.get("sha256") for path in permitted):
            continue
        for priority, path in enumerate(permitted):
            if path.get("sha256"):
                paths.append(
                    {
                        "id": doc["id"],
                        "origin": doc["origin"],
                        "source": path["source"],
                        "path": path["path"],
                        "sha256": path["sha256"],
                        "priority": priority,
                    }
                )
    sql = """
    WITH requested AS (
      SELECT * FROM jsonb_to_recordset(?::jsonb)
        AS d(id text, origin text, source text, path text, sha256 text, priority integer)
    ), base AS MATERIALIZED (
      SELECT DISTINCT ON (d.id,d.origin) d.*, a.sha256 AS live_sha,
             q.questions_json, q.revision, q.status,
             (q.artifact_id IS NOT NULL AND l.lineage_id IS NOT NULL
              AND q.content_hash=COALESCE(a.sha256,'')
              AND q.path=COALESCE(a.relative_path,a.path,'') AND q.policy_version=?
              AND q.chunk_digest=(SELECT COALESCE(md5(string_agg(
                c.id || ':' || c.text_hash || ':' || COALESCE(c.heading_path,''),
                '|' ORDER BY c.chunk_index,c.id)), '') FROM chunks c
                JOIN chunks_fts f ON f.chunk_id=c.id WHERE c.artifact_id=a.id)) AS current
        FROM requested d JOIN artifacts a ON a.id=d.id AND a.source_id=d.source
             AND a.relative_path=d.path AND a.sha256=d.sha256
        LEFT JOIN question_companions q ON q.artifact_id=a.id
        LEFT JOIN question_companion_lineages l ON l.artifact_id=a.id
       ORDER BY d.id,d.origin,d.priority
    ), expanded AS MATERIALIZED (
      SELECT b.*, q.value AS question, q.ordinality AS ordinal
        FROM base b CROSS JOIN LATERAL jsonb_array_elements(
          CASE WHEN b.current THEN b.questions_json::jsonb ELSE '[]'::jsonb END
        ) WITH ORDINALITY q(value,ordinality)
       WHERE (?='' OR position(? in lower(q.value->>'question'))>0
                    OR position(? in lower(q.value->>'minimal_answer'))>0)
         AND EXISTS (SELECT 1 FROM question_routes r WHERE r.artifact_id=b.id
                     AND r.revision=b.revision AND r.question_id=q.value->>'id')
         AND jsonb_typeof(q.value->'evidence')='array'
         AND jsonb_array_length(q.value->'evidence')>0
         AND NOT EXISTS (
           SELECT 1 FROM jsonb_array_elements(q.value->'evidence') e(value)
           LEFT JOIN chunks c ON c.id=e.value->>'chunk_id'
           WHERE CASE
             WHEN c.id IS NULL OR c.artifact_id<>b.id OR c.source_id<>b.source
               OR e.value->'locator'->>'kind' IS DISTINCT FROM 'text_span'
               OR e.value->'locator'->>'unit' IS DISTINCT FROM 'utf8_byte'
               OR COALESCE(e.value->'locator'->>'start','') !~ '^([0-9]{1,9})$'
               OR COALESCE(e.value->'locator'->>'end','') !~ '^([0-9]{1,9})$' THEN TRUE
             ELSE (e.value->'locator'->>'start')::int >= (e.value->'locator'->>'end')::int
               OR (e.value->'locator'->>'end')::int > octet_length(convert_to(c.text,'UTF8'))
               OR e.value->>'span_digest' IS DISTINCT FROM 'sha256:' || encode(sha256(substring(
                    convert_to(c.text,'UTF8') FROM (e.value->'locator'->>'start')::int+1
                    FOR (e.value->'locator'->>'end')::int-(e.value->'locator'->>'start')::int
                  )), 'hex') END)
    ), ranked AS MATERIALIZED (
      SELECT *, row_number() OVER (PARTITION BY id,origin ORDER BY ordinal)-1 AS rank
        FROM expanded
    ), picked AS (
      SELECT * FROM ranked ORDER BY rank,origin,id LIMIT ? OFFSET ?
    ), topic_counts AS (
      SELECT COALESCE(NULLIF(question->>'section',''),path) AS label, count(*) AS count
        FROM ranked GROUP BY 1
    ), status_counts AS (
      SELECT CASE WHEN current THEN status ELSE 'pending' END AS status, count(*) AS count
        FROM base GROUP BY 1
    )
    SELECT (SELECT count(*) FROM ranked) AS total,
           (SELECT COALESCE(jsonb_agg(jsonb_build_object('label',label,'count',count,
                     'row_kind','topic_overview') ORDER BY label),'[]'::jsonb)
              FROM topic_counts) AS topics,
           (SELECT COALESCE(jsonb_object_agg(status,count),'{}'::jsonb)
              FROM status_counts) AS statuses,
           (SELECT COALESCE(md5(string_agg(id || ':' || origin || ':' || COALESCE(revision,'') ||
                    ':' || COALESCE(status,'') || ':' || current::text || ':' ||
                    COALESCE(md5(questions_json),''), '|' ORDER BY id,origin)), '')
              FROM base) AS fingerprint,
           (SELECT COALESCE(md5(string_agg(id || ':' || origin || ':' ||
                   COALESCE(question->>'id','') || ':' || md5(question::text),
                   '|' ORDER BY rank,origin,id)), '') FROM ranked) AS result_fingerprint,
           (SELECT COALESCE(jsonb_agg(jsonb_build_object('id',id,'origin',origin,'source',source,
                    'path',path,'sha256',sha256,'revision',revision,'question',question)
                    ORDER BY rank,origin,id),'[]'::jsonb) FROM picked) AS rows
    """
    if fingerprint_only:
        prefix = sql.split("    ), expanded AS MATERIALIZED", 1)[0]
        fingerprint_sql = (
            prefix
            + """    )
          SELECT COALESCE(md5(string_agg(id || ':' || origin || ':' || COALESCE(revision,'') ||
                    ':' || COALESCE(status,'') || ':' || current::text || ':' ||
                    COALESCE(md5(questions_json),''), '|' ORDER BY id,origin)), '') AS fingerprint
            FROM base"""
        )
        return dict(state.rows(fingerprint_sql, (json.dumps(paths), VERSION))[0])
    result = dict(
        state.rows(sql, (json.dumps(paths), VERSION, needle, needle, needle, limit, offset))[0]
    )
    for key in ("topics", "statuses", "rows"):
        if isinstance(result[key], str):
            result[key] = json.loads(result[key])
    return result
