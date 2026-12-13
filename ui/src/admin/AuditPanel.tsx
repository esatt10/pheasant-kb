import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { AuditEvent, AuditFilters } from "../api/types";

/**
 * Admin → Audit: who did what in this region (`services/audit.py`, `GET
 * /audit`, MCP `list_audit_events`). The trail is append-only in the
 * database; this tab only reads it, a page at a time, and saves it as CSV or
 * JSON lines with the same filters.
 */
export function AuditPanel() {
  const [draft, setDraft] = useState<AuditFilters>({});
  const [filters, setFilters] = useState<AuditFilters>({});
  const events = useInfiniteQuery({
    queryKey: ["audit", filters],
    queryFn: ({ pageParam }) => api.audit(filters, pageParam || undefined),
    initialPageParam: "",
    getNextPageParam: (last) => last.next ?? undefined,
  });
  const save = useMutation({ mutationFn: (format: "csv" | "jsonl") => api.downloadAudit(filters, format) });
  const rows = events.data?.pages.flatMap((page) => page.events) ?? [];
  const field = (key: keyof AuditFilters, label: string, placeholder: string, type = "text") => (
    <label className="audit__field">
      <span className="muted small">{label}</span>
      <input
        className="text-input text-input--small"
        type={type}
        value={draft[key] ?? ""}
        placeholder={placeholder}
        onChange={(event) => setDraft({ ...draft, [key]: event.target.value || undefined })}
      />
    </label>
  );
  return (
    <section className="section controls-card audit">
      <h2>Audit trail</h2>
      <p className="muted small">
        Every grant, removal, owner change, verification and setting change, by person and by surface (UI, API or
        MCP). Nobody can edit or delete a row, an operator included.
      </p>
      <form
        className="audit__filters"
        onSubmit={(event) => {
          event.preventDefault();
          setFilters({
            ...draft,
            since: draft.since ? new Date(draft.since).toISOString() : undefined,
            until: draft.until ? new Date(`${draft.until}T23:59:59`).toISOString() : undefined,
          });
        }}
      >
        {field("actor", "Person", "name@company.com")}
        {field("action_prefix", "Action", "access.")}
        {field("entity_type", "On", "source")}
        {field("since", "From", "", "date")}
        {field("until", "To", "", "date")}
        <div className="audit__buttons">
          <button type="submit" className="btn btn--small">
            Filter
          </button>
          <button type="button" className="btn btn--small" disabled={save.isPending} onClick={() => save.mutate("csv")}>
            Export CSV
          </button>
          <button type="button" className="btn btn--small" disabled={save.isPending} onClick={() => save.mutate("jsonl")}>
            Export JSONL
          </button>
        </div>
      </form>
      {save.isError ? <div className="banner banner--error">{(save.error as Error).message}</div> : null}
      {events.isError ? <div className="banner banner--error">{(events.error as Error).message}</div> : null}
      {events.isLoading ? <p className="muted small">Loading…</p> : null}
      {events.data && rows.length === 0 ? <p className="muted small">Nothing has been recorded that matches.</p> : null}
      {rows.length ? (
        <div className="table-scroll table-scroll--cards">
          <table className="data-table data-table--cards">
            <thead>
              <tr>
                <th>When</th>
                <th>Who</th>
                <th>Did</th>
                <th>To</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((event) => (
                <AuditRow key={event.id} event={event} />
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {events.hasNextPage ? (
        <button
          type="button"
          className="btn btn--small"
          disabled={events.isFetchingNextPage}
          onClick={() => events.fetchNextPage()}
        >
          Older events
        </button>
      ) : null}
    </section>
  );
}

function AuditRow({ event }: { event: AuditEvent }) {
  const details = Object.entries(event.details ?? {})
    .map(([key, value]) => `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`)
    .join(" · ");
  return (
    <tr>
      <td data-label="When">{new Date(event.created_at).toLocaleString()}</td>
      <td data-label="Who">
        {event.actor ?? "the region"}
        {event.via ? <span className="pill admin-pill">{event.via}</span> : null}
      </td>
      <td data-label="Did">
        <code>{event.action}</code>
        {details ? <div className="muted small">{details}</div> : null}
      </td>
      <td data-label="To">
        {event.entity_type}
        {event.entity_id ? ` ${event.entity_id}` : ""}
        {event.knowledge_base ? <div className="muted small">{event.knowledge_base}</div> : null}
      </td>
    </tr>
  );
}
