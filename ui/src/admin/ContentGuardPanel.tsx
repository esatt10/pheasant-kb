import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type SettingScope } from "../api/client";
import type { GuardAction, GuardDocument, GuardPolicy } from "../api/types";
import { usePermissions } from "../state/permissions";

const CATEGORY_LABEL: Record<string, string> = {
  secrets: "Secrets (keys, passwords, tokens)",
  identifiers: "Identifiers (card, bank and ID numbers)",
  contact: "Contact details (email, phone)",
  personal: "Personal details (birth dates, home addresses)",
  custom: "Your own patterns",
};

const ACTION_LABEL: Record<GuardAction, string> = {
  mask: "Mask the value",
  hold: "Hold the document",
  block: "Block the document",
  allow: "Allow, record only",
};

/**
 * Content guard: what the region does when a document holds a secret, an
 * identifier or personal details, the GTM business-contact exception, and the
 * documents it found. The same operations as MCP `get_guard_policy`,
 * `set_guard_policy`, `list_sensitive_findings`, `resolve_finding` and
 * `scan_for_sensitive_content`, and `/guard/*` over HTTP. No value is ever
 * shown: a finding is a detector, a line and a short salted hash.
 */
export function ContentGuardPanel({ scope }: { scope?: SettingScope } = {}) {
  return (
    <>
      <PolicyPanel scope={scope} />
      <FindingsPanel />
    </>
  );
}

function PolicyPanel({ scope }: { scope?: SettingScope }) {
  const queryClient = useQueryClient();
  const key = ["guard-policy", scope?.knowledgeBase ?? null];
  const policy = useQuery({ queryKey: key, queryFn: () => api.guardPolicy(scope) });
  const change = useMutation({
    mutationFn: (body: Parameters<typeof api.configureGuard>[0]) => api.configureGuard(body, scope),
    onSuccess: (data) => {
      queryClient.setQueryData(key, data);
      void queryClient.invalidateQueries({ queryKey: ["guard-policy"] });
      void queryClient.invalidateQueries({ queryKey: ["setting-scopes"] });
    },
  });
  if (policy.isLoading) return <p className="muted small">Loading…</p>;
  if (policy.isError) return <div className="banner banner--error">{(policy.error as Error).message}</div>;
  const data: GuardPolicy = policy.data!;
  const toggleDetector = (name: string, on: boolean) => {
    const disabled = on ? data.disabled.filter((d) => d !== name) : [...data.disabled, name];
    if (!on && !window.confirm(`Stop detecting ${name}? This is recorded in the audit trail.`)) return;
    change.mutate({ disabled });
  };
  return (
    <section className="section controls-card" aria-labelledby="guard-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="guard-title">
          Sensitive content guard
        </h2>
        <span className={`pill ${data.enabled ? "pill--accent" : ""}`}>{data.enabled ? "On" : "Off"}</span>
      </div>
      <p className="muted small">
        Every document is checked as it is read, before it reaches search, answers or the graph. A
        masked value is replaced with a marker naming its kind; a held document waits for someone
        here to release or erase it. Values are never stored, only their kind, line and a salted
        hash.
      </p>
      {change.isError ? <div className="banner banner--error">{(change.error as Error).message}</div> : null}
      <fieldset className="controls-card__form" disabled={change.isPending}>
        <label className="small">
          <input
            type="checkbox"
            checked={data.enabled}
            onChange={(event) => {
              if (!event.target.checked && !window.confirm("Turn the content guard off? This is recorded in the audit trail."))
                return;
              change.mutate({ enabled: event.target.checked });
            }}
          />{" "}
          Check documents for sensitive content
        </label>
        <legend className="muted small">What to do with each kind</legend>
        {Object.entries(data.categories).map(([category, info]) => (
          <label key={category} className="small">
            {CATEGORY_LABEL[category] ?? category}{" "}
            <select
              value={info.action}
              onChange={(event) => change.mutate({ actions: { [category]: event.target.value as GuardAction } })}
            >
              {data.actions_available
                .filter((action) => action !== "allow" || info.can_allow)
                .map((action) => (
                  <option key={action} value={action}>
                    {ACTION_LABEL[action]}
                  </option>
                ))}
            </select>
          </label>
        ))}
      </fieldset>
      <div className="controls-card__form" data-testid="guard-exception">
        <p className="small">
          <strong>GTM exception: business contact details.</strong>{" "}
          <span className={`pill ${data.exception.enabled ? "pill--accent" : ""}`}>
            {data.exception.enabled ? "On" : "Off"}
          </span>
        </p>
        <p className="muted small">
          Applies to {data.exception.applies_to} only. It keeps {data.exception.keeps}, so company
          research still finds contact, location and outreach details. It never allows{" "}
          {data.exception.never_allows.join(" or ")}: those stay masked in GTM sources too. Workspace
          wide; changing it is recorded in the audit trail.
        </p>
        <label className="small">
          <input
            type="checkbox"
            checked={data.exception.enabled}
            disabled={change.isPending || Boolean(scope?.knowledgeBase)}
            onChange={(event) => change.mutate({ business_contact_exception: event.target.checked })}
          />{" "}
          Keep business contact details in GTM company research
        </label>
      </div>
      <details className="small">
        <summary>Detectors ({data.detectors.filter((d) => d.enabled).length} of {data.detectors.length} on)</summary>
        {data.detectors.map((detector) => (
          <label key={detector.name} className="small" style={{ display: "block" }}>
            <input
              type="checkbox"
              checked={detector.enabled}
              disabled={change.isPending}
              onChange={(event) => toggleDetector(detector.name, event.target.checked)}
            />{" "}
            {detector.name} <span className="muted">({detector.category}, {detector.severity})</span>
          </label>
        ))}
      </details>
    </section>
  );
}

function FindingsPanel() {
  const queryClient = useQueryClient();
  const { can } = usePermissions();
  const [status, setStatus] = useState<"open" | "released" | "dismissed" | "all">("open");
  const page = useQuery({
    queryKey: ["guard-findings", status],
    queryFn: () => api.guardFindings({ status, limit: 50 }),
  });
  const resolve = useMutation({
    mutationFn: api.resolveGuardFinding,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["guard-findings"] });
      void queryClient.invalidateQueries({ queryKey: ["guard-policy"] });
    },
  });
  const scan = useMutation({
    mutationFn: () => api.scanForSensitive({}),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["guard-findings"] }),
  });
  const decide = (doc: GuardDocument, action: "release" | "dismiss" | "erase") => {
    if (action === "erase" && !window.confirm(`Erase ${doc.relative_path}? It is removed and kept out of every sync.`))
      return;
    resolve.mutate({ source_name: doc.source, path: doc.relative_path, action });
  };
  return (
    <section className="section controls-card" aria-labelledby="guard-findings-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="guard-findings-title">
          What the guard found
        </h2>
        <select value={status} onChange={(event) => setStatus(event.target.value as typeof status)}>
          <option value="open">Open</option>
          <option value="released">Released</option>
          <option value="dismissed">Dismissed</option>
          <option value="all">All</option>
        </select>
      </div>
      <p className="small">
        <button
          type="button"
          className="btn btn--small"
          disabled={scan.isPending}
          onClick={() => scan.mutate()}
          title="Record findings in documents indexed before the guard was on (changes nothing)"
        >
          Scan indexed documents
        </button>
        {scan.data ? (
          <span className="muted"> Scanned {String(scan.data.scanned)}, flagged {String(scan.data.flagged)}.</span>
        ) : null}
        {scan.isError ? <span className="muted"> {(scan.error as Error).message}</span> : null}
      </p>
      {page.isLoading ? <p className="muted small">Loading…</p> : null}
      {page.isError ? <div className="banner banner--error">{(page.error as Error).message}</div> : null}
      {resolve.isError ? <div className="banner banner--error">{(resolve.error as Error).message}</div> : null}
      {page.data && !page.data.documents.length ? <p className="muted small">Nothing found.</p> : null}
      {page.data?.documents.length ? (
        <table className="table small">
          <thead>
            <tr>
              <th>Document</th>
              <th>Found</th>
              <th>State</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {page.data.documents.map((doc) => (
              <tr key={`${doc.source}/${doc.relative_path}`}>
                <td>
                  {doc.source}/{doc.relative_path}
                </td>
                <td>
                  {doc.findings.map((f) => (
                    <div key={`${f.detector}-${f.line}-${f.value_hash}`}>
                      {f.detector}
                      {f.line ? ` (line ${f.line})` : ""}
                      {f.occurrences > 1 ? ` x${f.occurrences}` : ""}
                      {f.exception ? <span className="pill"> GTM exception</span> : null}
                    </div>
                  ))}
                </td>
                <td>{doc.meaning}</td>
                <td>
                  {doc.status === "open" && (doc.outcome === "hold" || doc.outcome === "block") ? (
                    <button type="button" className="btn btn--small" onClick={() => decide(doc, "release")}>
                      Release
                    </button>
                  ) : null}
                  {doc.status === "open" ? (
                    <button type="button" className="btn btn--small" onClick={() => decide(doc, "dismiss")}>
                      Dismiss
                    </button>
                  ) : null}
                  {can("sources.manage") ? (
                    <button type="button" className="btn btn--small btn--danger" onClick={() => decide(doc, "erase")}>
                      Erase
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}
