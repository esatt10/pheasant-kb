import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, api } from "../api/client";
import type { CandidateInteraction, MemoryCandidate } from "../api/types";

const PAGE = 25;

interface Selection {
  candidate: MemoryCandidate;
  call: CandidateInteraction;
  keyId: string | null;
}

function relative(iso: string): string {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return iso;
  const seconds = Math.max(0, (Date.now() - then) / 1000);
  if (seconds < 90) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)}d ago`;
}

function parseList(raw: string | null | undefined): string[] {
  if (!raw) return [];
  try {
    const value = JSON.parse(raw);
    return Array.isArray(value) ? value.map(String) : [];
  } catch {
    return [];
  }
}

function parseObject(raw: string | null | undefined): Record<string, unknown> {
  if (!raw) return {};
  try {
    const value = JSON.parse(raw);
    return value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

function keyLabel(id: string): { head: string; hash: string | null } {
  const chunk = /^chunk:[^:]+:(.+):sha256=([0-9a-f]+):chunk=(\d+)$/.exec(id);
  if (chunk) return { head: `${chunk[1]} #${Number(chunk[3])}`, hash: chunk[2] };
  const artifact = /^file:[^:]+:(.+):branch=([^:]*)$/.exec(id);
  if (artifact) return { head: artifact[1], hash: null };
  return { head: id, hash: null };
}

function KeyContent({ keyId }: { keyId: string }) {
  const content = useQuery({
    queryKey: ["node-content", keyId],
    queryFn: () => api.nodeContent(keyId),
    retry: false,
  });

  if (content.isPending) return <p className="candidate__hint">Resolving the key…</p>;
  if (content.isError) {
    const status = content.error instanceof ApiError ? content.error.status : 0;
    if (status === 404) {
      return (
        <p className="sidepanel__note">
          This key does not resolve in the current index. It names an exact
          content hash, so the text it was cut from has changed or been removed
          since the call — what came back then is not what is indexed now.
        </p>
      );
    }
    if (status === 403) {
      return <p className="sidepanel__note">You are not permitted to read the content behind this key.</p>;
    }
    return <p className="error">{String(content.error)}</p>;
  }

  const text = content.data.content;
  if (!text) {
    return <p className="sidepanel__note">The key resolves, but the row carries no text.</p>;
  }
  return <pre className="sidepanel__content">{text}</pre>;
}

function KeyRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="sidepanel__kv">
      <span className="sidepanel__k">{label}</span>
      <code className="sidepanel__v">{value}</code>
    </div>
  );
}

function CriteriaPanel({
  selection,
  onFocusKey,
  onClear,
}: {
  selection: Selection;
  onFocusKey: (keyId: string | null) => void;
  onClear: () => void;
}) {
  const { candidate, call, keyId } = selection;
  const ids = parseList(call.result_ids_json);
  const paths = parseList(call.result_paths_json);
  const criteria = parseObject(call.criteria_json);
  const criteriaEntries = Object.entries(criteria).filter(
    ([, value]) => value !== null && value !== undefined && value !== "",
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (keyId) onFocusKey(null);
      else onClear();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [keyId, onFocusKey, onClear]);

  return (
    <aside className="sidepanel" aria-label="Selected call">
      <header className="sidepanel__head">
        <div className="sidepanel__title">
          <code>{call.operation}</code>
          <span className="candidate__hint">{relative(call.started_at)}</span>
        </div>
        <button type="button" className="sidepanel__close" onClick={onClear} aria-label="Clear selection">
          Clear
        </button>
      </header>
      <p className="sidepanel__sub candidate__hint">
        One call behind <code>{candidate.rule_id}</code>
      </p>

      <div className="sidepanel__body">
        <h4 className="sidepanel__h">Correlation keys</h4>
        <KeyRow label="trace" value={call.trace_id} />
        <KeyRow label="span" value={call.span_id} />
        {call.parent_span_id && <KeyRow label="parent" value={call.parent_span_id} />}
        <KeyRow label="event" value={call.id} />

        <h4 className="sidepanel__h">Criteria</h4>
        {criteriaEntries.length === 0 ? (
          <p className="sidepanel__note">
            No criteria were recorded — the call ran with this region&rsquo;s
            defaults.
          </p>
        ) : (
          <div>
            {criteriaEntries.map(([key, value]) => (
              <KeyRow
                key={key}
                label={key}
                value={typeof value === "string" ? value : JSON.stringify(value)}
              />
            ))}
          </div>
        )}

        <h4 className="sidepanel__h">Asked</h4>
        <p className="sidepanel__ask">{call.query_text ?? <em>redacted</em>}</p>

        {call.answer_text && (
          <>
            <h4 className="sidepanel__h">Answered</h4>
            <pre className="sidepanel__content sidepanel__content--short">{call.answer_text}</pre>
          </>
        )}

        <h4 className="sidepanel__h">
          Content keys
          {ids.length > 0 && <span className="candidates__count">{ids.length}</span>}
        </h4>
        {ids.length === 0 ? (
          <p className="sidepanel__note">
            {paths.length > 0
              ? "This surface answered with paths rather than ids, so there is nothing here to resolve."
              : "Nothing came back — this call is evidence of a gap, not of a match."}
          </p>
        ) : (
          <>
            <p className="sidepanel__note">Select one to read what it names.</p>
            <ul className="sidepanel__keys">
              {ids.map((id) => {
                const { head, hash } = keyLabel(id);
                const isOpen = keyId === id;
                return (
                  <li key={id}>
                    <button
                      type="button"
                      className="sidepanel__key"
                      onClick={() => onFocusKey(isOpen ? null : id)}
                      aria-expanded={isOpen}
                      title={id}
                    >
                      <span className="sidepanel__key-head">
                        {isOpen ? "▾" : "▸"} {head}
                      </span>
                      {hash && <code className="sidepanel__key-hash">sha256={hash.slice(0, 12)}…</code>}
                    </button>
                    {isOpen && (
                      <div className="sidepanel__resolved">
                        <KeyRow label="id" value={id} />
                        <KeyContent keyId={id} />
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        )}

        {paths.length > 0 && (
          <>
            <h4 className="sidepanel__h">Paths</h4>
            <ul className="sidepanel__paths">
              {paths.map((path) => (
                <li key={path}>
                  <code className="candidate__path">{path}</code>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </aside>
  );
}

function Evidence({
  candidate,
  selection,
  onSelect,
}: {
  candidate: MemoryCandidate;
  selection: Selection | null;
  onSelect: (call: CandidateInteraction, keyId: string | null) => void;
}) {
  const [showTrace, setShowTrace] = useState(false);
  const trail = useQuery({
    queryKey: ["memory-candidate-evidence", candidate.id],
    queryFn: () => api.artifactCandidateEvidence(candidate.id),
    retry: false,
  });

  if (trail.isPending) return <p className="candidate__hint">Loading the evidence…</p>;
  if (trail.isError) {
    return <p className="error">Could not load the evidence: {String(trail.error)}</p>;
  }

  const { interactions, named, found } = trail.data;
  const selectedCall = selection?.candidate.id === candidate.id ? selection.call.id : null;

  return (
    <div className="candidate__evidence">
      <div className="candidate__evidence-head">
        <strong>Why this was proposed</strong>
        {found < named && (
          <span className="candidate__hint">
            {found} of {named} recorded calls still in the hot window — the rest
            have aged out past the retention window.
          </span>
        )}
      </div>

      {interactions.length === 0 ? (
        <p className="candidate__hint">
          No contributing calls are still retained. The counts above remain the
          totals the rule actually saw.
        </p>
      ) : (
        <table className="candidate__calls">
          <thead>
            <tr>
              <th>Asked</th>
              <th>Came back</th>
              <th>Where</th>
              <th>When</th>
            </tr>
          </thead>
          <tbody>
            {interactions.map((call) => {
              const paths = parseList(call.result_paths_json);
              return (
                <tr key={call.id}>
                  <td className="candidate__q">{call.query_text ?? <em>redacted</em>}</td>
                  <td>
                    {paths.length === 0 ? (
                      <em className="candidate__nothing">nothing</em>
                    ) : (
                      paths.slice(0, 3).map((path) => (
                        <code key={path} className="candidate__path">
                          {path}
                        </code>
                      ))
                    )}
                    {paths.length > 3 && (
                      <span className="candidate__hint"> +{paths.length - 3}</span>
                    )}
                  </td>
                  <td className="candidate__hint">
                    {call.modality} · {call.session_id ?? "—"}
                  </td>
                  <td className="candidate__hint">{relative(call.started_at)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      {interactions.length > 0 && (
        <>
          <button
            type="button"
            className="candidate__disclose"
            onClick={() => setShowTrace((open) => !open)}
            aria-expanded={showTrace}
          >
            {showTrace ? "▾" : "▸"} Trace — the steps that led here
          </button>
          {showTrace && (
            <>
              <p className="candidate__hint candidate__trace-hint">
                Select a key or the criteria to open the call beside the list.
              </p>
              <ol className="candidate__trace">
                {interactions.map((call) => {
                  const isSelected = selectedCall === call.id;
                  const keyCount = parseList(call.result_ids_json).length;
                  const hasCriteria = Object.keys(parseObject(call.criteria_json)).length > 0;
                  return (
                    <li key={call.id} className={isSelected ? "candidate__trace--on" : undefined}>
                      <span className={`candidate__status candidate__status--${call.status}`}>
                        {call.status}
                      </span>
                      <code>{call.operation}</code>
                      <span className="candidate__hint">
                        {call.duration_ms === null ? "—" : `${call.duration_ms.toFixed(1)}ms`}
                      </span>
                      <span className="candidate__hint">trace</span>
                      <button
                        type="button"
                        className="candidate__key"
                        onClick={() => onSelect(call, null)}
                        aria-pressed={isSelected}
                        title={`trace id ${call.trace_id}`}
                      >
                        {call.trace_id.slice(0, 12)}
                      </button>
                      <span className="candidate__hint">span</span>
                      <button
                        type="button"
                        className="candidate__key"
                        onClick={() => onSelect(call, null)}
                        aria-pressed={isSelected}
                        title={`span id ${call.span_id}`}
                      >
                        {call.span_id.slice(0, 8)}
                      </button>
                      {call.parent_span_id && (
                        <>
                          <span className="candidate__hint">← parent</span>
                          <button
                            type="button"
                            className="candidate__key"
                            onClick={() => onSelect(call, null)}
                            aria-pressed={isSelected}
                            title={`parent span id ${call.parent_span_id}`}
                          >
                            {call.parent_span_id.slice(0, 8)}
                          </button>
                        </>
                      )}
                      {hasCriteria && (
                        <button
                          type="button"
                          className="candidate__key candidate__key--criteria"
                          onClick={() => onSelect(call, null)}
                          aria-pressed={isSelected}
                          title="the criteria this search ran under"
                        >
                          criteria
                        </button>
                      )}
                      {keyCount > 0 && (
                        <button
                          type="button"
                          className="candidate__key candidate__key--criteria"
                          onClick={() => onSelect(call, null)}
                          aria-pressed={isSelected}
                          title="the content-addressed ids this call returned"
                        >
                          {keyCount} key{keyCount === 1 ? "" : "s"}
                        </button>
                      )}
                    </li>
                  );
                })}
                <li className="candidate__trace-end">
                  <span className="candidate__status candidate__status--formed">consolidated</span>
                  <span className="candidate__hint">
                    {candidate.rule_id} proposed “{candidate.text}” from the{" "}
                    {candidate.observations} call{candidate.observations === 1 ? "" : "s"} above,
                    across {candidate.sessions} session
                    {candidate.sessions === 1 ? "" : "s"}.
                  </span>
                </li>
              </ol>
            </>
          )}
        </>
      )}
    </div>
  );
}

export function CandidateReview() {
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [opened, setOpened] = useState<Set<string>>(new Set());
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [shown, setShown] = useState<Record<string, number>>({});
  const [selection, setSelection] = useState<Selection | null>(null);

  useEffect(() => {
    const root = document.documentElement;
    if (selection) root.style.setProperty("--side-panel", "24rem");
    else root.style.removeProperty("--side-panel");
    return () => {
      root.style.removeProperty("--side-panel");
    };
  }, [selection]);

  const listing = useQuery({
    queryKey: ["memory-candidates"],
    queryFn: () => api.artifactCandidates({ status: "pending" }),
    retry: false,
  });

  const decide = useMutation({
    mutationFn: async ({ ids, promote }: { ids: string[]; promote: boolean }) => {
      for (const id of ids) {
        if (promote) await api.promoteArtifactCandidate(id);
        else await api.rejectArtifactCandidate(id);
      }
      return ids.length;
    },
    onSuccess: (_count, { ids }) => {
      setSelected(new Set());
      setSelection((current) =>
        current && ids.includes(current.candidate.id) ? null : current,
      );
      queryClient.invalidateQueries({ queryKey: ["memory-candidates"] });
      queryClient.invalidateQueries({ queryKey: ["artifact-records"] });
      queryClient.invalidateQueries({ queryKey: ["artifacts"] });
    },
  });

  const candidates = listing.data?.candidates ?? [];

  const groups = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    const matching = needle
      ? candidates.filter(
          (c) =>
            c.text.toLowerCase().includes(needle) ||
            c.rule_id.toLowerCase().includes(needle) ||
            (c.subject ?? "").toLowerCase().includes(needle),
        )
      : candidates;
    const byRule = new Map<string, MemoryCandidate[]>();
    for (const candidate of matching) {
      const bucket = byRule.get(candidate.rule_id) ?? [];
      bucket.push(candidate);
      byRule.set(candidate.rule_id, bucket);
    }
    for (const bucket of byRule.values()) {
      bucket.sort(
        (a, b) => b.sessions - a.sessions || b.observations - a.observations ||
          a.text.localeCompare(b.text),
      );
    }
    return [...byRule.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [candidates, filter]);

  if (listing.isError || candidates.length === 0) return null;

  const visible = groups.flatMap(([, bucket]) => bucket).map((c) => c.id);
  const allVisibleSelected =
    visible.length > 0 && visible.every((id) => selected.has(id));

  const toggle = (set: Set<string>, id: string) => {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  };

  const select = (candidate: MemoryCandidate) => (call: CandidateInteraction, keyId: string | null) =>
    setSelection((current) =>
      current && current.candidate.id === candidate.id && current.call.id === call.id && current.keyId === keyId
        ? null
        : { candidate, call, keyId },
    );

  return (
    <section className="section candidates">
      <h2>
        Proposed <span className="candidates__count">{candidates.length}</span>
      </h2>
      <p className="section__hint">
        Patterns this region noticed in how it is used. <strong>These are not
        published artifacts yet</strong> — nothing here is retrievable until you promote
        it. Open one to see the calls it came from. Rejecting is permanent: it
        will not be proposed again.
      </p>

      <div className="candidates__toolbar">
        <input
          className="input"
          type="search"
          placeholder="Filter proposals…"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          aria-label="Filter proposals"
        />
        <label className="candidates__all">
          <input
            type="checkbox"
            checked={allVisibleSelected}
            onChange={() =>
              setSelected(allVisibleSelected ? new Set() : new Set(visible))
            }
          />
          Select all shown
        </label>
        <span className="candidates__selection">
          {selected.size > 0 ? `${selected.size} selected` : ""}
        </span>
        <button data-permission="artifacts.manage"
          type="button"
          className="button button--primary"
          disabled={selected.size === 0 || decide.isPending}
          onClick={() => decide.mutate({ ids: [...selected], promote: true })}
        >
          Promote
        </button>
        <button data-permission="artifacts.manage"
          type="button"
          className="button"
          disabled={selected.size === 0 || decide.isPending}
          onClick={() => decide.mutate({ ids: [...selected], promote: false })}
        >
          Reject
        </button>
      </div>
      {decide.isError && <p className="error">{String(decide.error)}</p>}

      {groups.map(([rule, bucket]) => {
        const isCollapsed = collapsed.has(rule);
        const limit = shown[rule] ?? PAGE;
        const groupIds = bucket.map((c) => c.id);
        const groupSelected = groupIds.every((id) => selected.has(id));
        return (
          <div className="candidates__group" key={rule}>
            <div className="candidates__group-head">
              <button
                type="button"
                className="candidate__disclose"
                onClick={() => setCollapsed(toggle(collapsed, rule))}
                aria-expanded={!isCollapsed}
              >
                {isCollapsed ? "▸" : "▾"} <code>{rule}</code>
                <span className="candidates__count">{bucket.length}</span>
              </button>
              <button
                type="button"
                className="candidates__link"
                onClick={() =>
                  setSelected((current) => {
                    const next = new Set(current);
                    groupIds.forEach((id) => (groupSelected ? next.delete(id) : next.add(id)));
                    return next;
                  })
                }
              >
                {groupSelected ? "clear group" : "select group"}
              </button>
            </div>

            {!isCollapsed &&
              bucket.slice(0, limit).map((candidate) => {
                const isOpen = opened.has(candidate.id);
                return (
                  <div className="candidate" key={candidate.id}>
                    <div className="candidate__row">
                      <input
                        type="checkbox"
                        checked={selected.has(candidate.id)}
                        onChange={() => setSelected(toggle(selected, candidate.id))}
                        aria-label={`Select ${candidate.text}`}
                      />
                      <button
                        type="button"
                        className="candidate__disclose"
                        onClick={() => setOpened(toggle(opened, candidate.id))}
                        aria-expanded={isOpen}
                        aria-label={isOpen ? "Hide evidence" : "Show evidence"}
                      >
                        {isOpen ? "▾" : "▸"}
                      </button>
                      <span className="candidate__text">{candidate.text}</span>
                      <span className="chip">{candidate.kind}</span>
                      <span className="chip">{candidate.scope}</span>
                      <span className="candidate__strength" title="how strong the evidence is">
                        {candidate.observations}× / {candidate.sessions} session
                        {candidate.sessions === 1 ? "" : "s"}
                      </span>
                      <span className="candidate__hint">{relative(candidate.last_seen)}</span>
                      <span className="candidate__row-actions">
                        <button data-permission="artifacts.manage"
                          type="button"
                          className="button button--primary"
                          disabled={decide.isPending}
                          onClick={() =>
                            decide.mutate({ ids: [candidate.id], promote: true })
                          }
                        >
                          Promote
                        </button>
                        <button data-permission="artifacts.manage"
                          type="button"
                          className="button"
                          disabled={decide.isPending}
                          onClick={() =>
                            decide.mutate({ ids: [candidate.id], promote: false })
                          }
                        >
                          Reject
                        </button>
                      </span>
                    </div>
                    {isOpen && (
                      <Evidence
                        candidate={candidate}
                        selection={selection}
                        onSelect={select(candidate)}
                      />
                    )}
                  </div>
                );
              })}

            {!isCollapsed && bucket.length > limit && (
              <button
                type="button"
                className="candidates__link"
                onClick={() => setShown({ ...shown, [rule]: limit + PAGE })}
              >
                Show {Math.min(PAGE, bucket.length - limit)} more of {bucket.length}
              </button>
            )}
          </div>
        );
      })}

      {selection && (
        <CriteriaPanel
          selection={selection}
          onFocusKey={(keyId) =>
            setSelection((current) => (current ? { ...current, keyId } : current))
          }
          onClear={() => setSelection(null)}
        />
      )}
    </section>
  );
}
