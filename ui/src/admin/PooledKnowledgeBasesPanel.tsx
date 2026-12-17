import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, getActiveKnowledgeBase, setActiveKnowledgeBase } from "../api/client";
import {
  expiresIn,
  knowledgeBases,
  type KnowledgeBaseEntry,
} from "../api/knowledgeBases";
import { NewKnowledgeBaseDialog } from "../components/KnowledgeBaseSwitcher";
import { usePermissions } from "../state/permissions";
import { bytes, compact } from "./UsagePanel";

/**
 * Every knowledge base sharing this region, in one table: size, freshness,
 * the last week's requests and when each one ends. The same service answers
 * `GET /knowledge-bases/overview` and MCP `list_knowledge_bases(overview)`.
 * Archiving, restoring, removing and pinning are each one button; removal
 * waits out the grace period and can be cancelled until then. An Admin
 * (`security.manage`) can also remove one now, skipping that wait, after
 * typing its id (`POST /knowledge-bases/{kb}/remove-now`).
 */
export function PooledKnowledgeBasesPanel() {
  const queryClient = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [removing, setRemoving] = useState<KnowledgeBaseEntry | null>(null);
  const [schedulingRemoval, setSchedulingRemoval] = useState<KnowledgeBaseEntry | null>(null);
  const { can } = usePermissions();
  const overview = useQuery({
    queryKey: ["knowledge-bases", "overview"],
    queryFn: knowledgeBases.overview,
    retry: false,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
  const act = useMutation({
    mutationFn: ({ id, action }: { id: string; action: Action }) => ACTIONS[action](id),
    onSuccess: refresh,
  });

  if (overview.isLoading) return <p className="muted small">Loading…</p>;
  if (overview.isError) {
    return <div className="banner banner--error">{(overview.error as Error).message}</div>;
  }
  const data = overview.data!;
  const { totals, settings } = data;

  return (
    <section className="section">
      <h2 className="section__title">Knowledge bases in this region</h2>
      <div className="stat-row admin-stats">
        <Stat value={totals.knowledge_bases} label="Knowledge bases" />
        <Stat value={totals.short_lived} label="Short-lived" />
        <Stat value={totals.archived} label="Archived or being removed" />
        <Stat value={compact(totals.documents)} label="Documents" />
        <Stat value={bytes(totals.bytes)} label="Indexed" />
        {totals.storage ? (
          <>
            <Stat value={bytes(totals.storage.vector_resident_bytes)} label="Vectors in memory" />
            {totals.storage.postgres_content_bytes != null ? (
              <Stat value={bytes(totals.storage.postgres_content_bytes)} label="Database content" />
            ) : null}
          </>
        ) : null}
      </div>
      <p className="muted small">
        Each shares this region's indexer, search and database, so a new one adds no compute. Up to{" "}
        {settings.max_pooled} may exist at once
        {settings.default_ttl_days ? `; new ones expire after ${settings.default_ttl_days} days unless set otherwise` : ""}
        . Removal waits {settings.purge_grace_hours} hours and can be cancelled until then.
        {settings.pooled_limit_gb ? ` Each holds at most ${settings.pooled_limit_gb} GB of indexed content.` : ""}
      </p>
      <p>
        <button className="btn btn--primary" type="button" onClick={() => setCreating(true)}>
          New knowledge base
        </button>
      </p>
      {act.isError ? <div className="banner banner--error">{(act.error as Error).message}</div> : null}
      <table className="data-table">
        <thead>
          <tr>
            <th>Knowledge base</th>
            <th>Documents</th>
            <th>Storage</th>
            <th>Last synced</th>
            <th>Requests (7 d)</th>
            <th>Lifetime</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {data.knowledge_bases.map((kb) => (
            <Row
              key={kb.id}
              kb={kb}
              busy={act.isPending}
              onAct={(action) => act.mutate({ id: kb.id, action })}
              onRequestRemove={() => setSchedulingRemoval(kb)}
              onRemoveNow={can("security.manage") ? () => setRemoving(kb) : undefined}
            />
          ))}
        </tbody>
      </table>
      {creating ? (
        <NewKnowledgeBaseDialog
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            void refresh();
          }}
        />
      ) : null}
      {removing ? (
        <RemovalDialog
          kb={removing}
          immediate
          onClose={() => setRemoving(null)}
          onRemoved={() => {
            setRemoving(null);
            void refresh();
          }}
        />
      ) : null}
      {schedulingRemoval ? (
        <RemovalDialog
          kb={schedulingRemoval}
          onClose={() => setSchedulingRemoval(null)}
          onRemoved={() => {
            setSchedulingRemoval(null);
            void refresh();
          }}
        />
      ) : null}
    </section>
  );
}

/**
 * Remove a knowledge base now, without the grace period. The region asks for
 * the id typed back (`REMOVAL_CONFIRMATION_REQUIRED` otherwise), so a slip of
 * the mouse cannot do it, and records it in the audit trail.
 */
function RemovalDialog({
  kb,
  immediate = false,
  onClose,
  onRemoved,
}: {
  kb: KnowledgeBaseEntry;
  immediate?: boolean;
  onClose: () => void;
  onRemoved: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const impact = useQuery({ queryKey: ["knowledge-bases", kb.id, "removal-impact"], queryFn: () => knowledgeBases.removalImpact(kb.id), retry: false });
  const remove = useMutation({
    mutationFn: async () => immediate
      ? knowledgeBases.removeNow(kb.id, typed.trim(), acknowledged)
      : knowledgeBases.remove(kb.id, acknowledged),
    onSuccess: onRemoved,
  });
  const matches = !immediate || typed.trim() === kb.id;
  const hasDependents = impact.data?.has_dependents === true;
  const ready = !!impact.data && !impact.isFetching && !impact.isError && (!hasDependents || acknowledged);
  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal modal--narrow" role="dialog" aria-label={immediate ? `Remove ${kb.name} now` : `Schedule removal of ${kb.name}`} onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>{immediate ? `Remove ${kb.name} now` : `Schedule removal of ${kb.name}`}</h2>
          <button className="btn btn--ghost btn--icon" type="button" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </header>
        <form
          className="admin-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (matches && ready && !remove.isPending) remove.mutate();
          }}
        >
          <p className="admin-form__wide">
            {immediate
              ? <>This skips the waiting period and cannot be undone. Its {kb.source_count} source{kb.source_count === 1 ? "" : "s"}, {compact(kb.documents)} documents and index will be removed now for everyone who uses it.</>
              : <>Removal is scheduled after the region&apos;s grace period; you can cancel it before then. Its {kb.source_count} source{kb.source_count === 1 ? "" : "s"} and {compact(kb.documents)} documents will be removed.</>}
          </p>
          {impact.isLoading ? <p className="muted small admin-form__wide">Checking saved compositions…</p> : null}
          {impact.isError ? <div className="banner banner--error admin-form__wide">Could not check compositions: {(impact.error as Error).message}</div> : null}
          {hasDependents ? (
            <div className="admin-form__wide">
              <strong>Other knowledge bases depend on this KB.</strong>
              <ul>
                {impact.data!.dependents.map((dependent) => <li key={dependent.id}>{dependent.id} (revision {dependent.revision})</li>)}
                {impact.data!.other_dependents ? <li>One or more private builds you cannot view</li> : null}
              </ul>
              <label style={{display:"flex",alignItems:"flex-start",gap:8}}>
                <input type="checkbox" style={{width:"auto",flex:"none"}} checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} />
                I understand these knowledge bases may lose access to files and search results.
              </label>
            </div>
          ) : null}
          {immediate ? (
            <label className="field admin-form__wide">
              <span>Type <code>{kb.id}</code> to confirm</span>
              <input value={typed} onChange={(event) => setTyped(event.target.value)} autoFocus spellCheck={false} />
            </label>
          ) : null}
          {remove.isError ? <div className="banner banner--error admin-form__wide">{(remove.error as Error).message}</div> : null}
          <div className="admin-form__wide">
            <button className="btn btn--danger" type="submit" disabled={!matches || !ready || remove.isPending}>
              {remove.isPending ? "Removing…" : immediate ? "Remove now" : "Schedule removal"}
            </button>
            <button className="btn" type="button" onClick={onClose}>
              Cancel
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

type Action = "archive" | "restore" | "cancelRemoval" | "pin" | "unpin";

const ACTIONS: Record<Action, (id: string) => Promise<KnowledgeBaseEntry>> = {
  archive: knowledgeBases.archive,
  restore: knowledgeBases.restore,
  cancelRemoval: knowledgeBases.cancelRemoval,
  pin: (id) => knowledgeBases.update(id, { pinned: true }),
  unpin: (id) => knowledgeBases.update(id, { pinned: false }),
};

function Stat({ value, label }: { value: number | string; label: string }) {
  return (
    <div className="stat">
      <span className="stat__value">{value}</span>
      <span className="stat__label">{label}</span>
    </div>
  );
}

function Storage({ storage }: { storage?: KnowledgeBaseEntry["storage"] }) {
  if (!storage) return <>—</>;
  const db = storage.postgres_bytes.estimate;
  return (
    <>
      {compact(storage.chunks)} passages
      <div className="muted small" title="Vectors on disk and held in memory; the database share is an estimate">
        vectors {bytes(storage.vector_bytes.disk)} · in memory {bytes(storage.vector_bytes.resident)}
        {db != null ? ` · database ~${bytes(db)}` : ""}
      </div>
      {storage.reused_embeddings_30d ? (
        <div className="muted small">{compact(storage.reused_embeddings_30d)} embeddings reused (30 d)</div>
      ) : null}
      {storage.limit_used != null ? (
        <div className="muted small">{Math.round(storage.limit_used * 100)}% of its {storage.limit_gb} GB limit</div>
      ) : null}
    </>
  );
}

function Row({
  kb,
  busy,
  onAct,
  onRequestRemove,
  onRemoveNow,
}: {
  kb: KnowledgeBaseEntry;
  busy: boolean;
  onAct: (action: Action) => void;
  onRequestRemove: () => void;
  onRemoveNow?: () => void;
}) {
  const configured = kb.kind === "configured";
  const active = (getActiveKnowledgeBase() || null) === (configured ? null : kb.id);
  const [team, setTeam] = useState(false);
  return (
    <>
    <tr className={kb.lifecycle === "active" ? undefined : "row--disabled"}>
      <td>
        {kb.name}
        {configured ? <span className="pill admin-pill">this region's own</span> : null}
        {active ? <span className="pill pill--accent admin-pill">open here</span> : null}
        <div className="muted small">
          {kb.id}
          {kb.owner ? ` · ${kb.owner}` : ""}
          {kb.visibility === "owner" ? " · owner only" : ""}
          {kb.visibility === "members" ? " · members only" : ""}
          {kb.copied_from ? ` · copied from ${kb.copied_from}` : ""}
        </div>
      </td>
      <td>
        {compact(kb.documents)}
        <div className="muted small">
          {kb.source_count} source{kb.source_count === 1 ? "" : "s"} · {bytes(kb.bytes)}
        </div>
      </td>
      <td className="small">
        <Storage storage={kb.storage} />
      </td>
      <td className="small">{kb.last_indexed_at ? new Date(kb.last_indexed_at).toLocaleString() : "—"}</td>
      <td>{kb.activity ? compact(kb.activity.requests_7d) : "—"}</td>
      <td className="small">{lifetime(kb)}</td>
      <td className="small">
        {configured ? null : (
          <span className="admin-actions">
            {kb.lifecycle === "active" && !active ? (
              <button className="btn btn--small" type="button" onClick={() => open(kb.id)}>
                Open
              </button>
            ) : null}
            <a className="btn btn--small" href={`/builder?kb=${encodeURIComponent(kb.id)}`}>
              Open canvas
            </a>
            {kb.lifecycle === "active" ? (
              <>
                <button className="btn btn--small" type="button" aria-expanded={team} onClick={() => setTeam(!team)}>
                  Members
                </button>
                <button className="btn btn--small" type="button" disabled={busy} onClick={() => onAct(kb.pinned ? "unpin" : "pin")}>
                  {kb.pinned ? "Unpin" : "Pin"}
                </button>
                <button className="btn btn--small" type="button" disabled={busy} onClick={() => onAct("archive")}>
                  Archive
                </button>
              </>
            ) : null}
            {kb.lifecycle === "archived" ? (
              <button className="btn btn--small" type="button" disabled={busy} onClick={() => onAct("restore")}>
                Restore
              </button>
            ) : null}
            {kb.lifecycle === "purge_scheduled" ? (
              <button className="btn btn--small" type="button" disabled={busy} onClick={() => onAct("cancelRemoval")}>
                Keep it
              </button>
            ) : (
              <button
                className="btn btn--small btn--danger"
                type="button"
                disabled={busy}
                onClick={onRequestRemove}
              >
                Remove
              </button>
            )}
            {onRemoveNow ? (
              <button className="btn btn--small btn--danger" type="button" disabled={busy} onClick={onRemoveNow}>
                Remove now
              </button>
            ) : null}
          </span>
        )}
      </td>
    </tr>
    {team ? (
      <tr>
        <td colSpan={7}>
          <Members kb={kb} />
        </td>
      </tr>
    ) : null}
    </>
  );
}

/**
 * A team space: who is in a pooled knowledge base (`GET
 * /knowledge-bases/{kb}/members`). With visibility "members" only they, its
 * owner and the region's Admins can open it; sharing in Drive or SharePoint
 * still decides which documents each of them sees. A `group:<name>` member
 * admits everyone the identity provider lists in that group.
 */
function Members({ kb }: { kb: KnowledgeBaseEntry }) {
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const members = useQuery({ queryKey: ["knowledge-bases", kb.id, "members"], queryFn: () => api.knowledgeBaseMembers(kb.id) });
  const settle = { onSuccess: () => queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] }) };
  const add = useMutation({ mutationFn: (member: string) => api.addKnowledgeBaseMember(kb.id, member), ...settle });
  const remove = useMutation({ mutationFn: (member: string) => api.removeKnowledgeBaseMember(kb.id, member), ...settle });
  const visibility = useMutation({
    mutationFn: (value: "everyone" | "owner" | "members") => knowledgeBases.update(kb.id, { visibility: value }),
    ...settle,
  });
  const error = add.error ?? remove.error ?? visibility.error ?? members.error;
  return (
    <div className="team-members">
      <label className="team-members__row">
        <span className="muted small">Who can open it</span>
        <select
          className="text-input text-input--small"
          value={kb.visibility}
          disabled={visibility.isPending}
          onChange={(event) => visibility.mutate(event.target.value as "everyone" | "owner" | "members")}
        >
          <option value="everyone">Everyone in the region</option>
          <option value="members">Its members</option>
          <option value="owner">Only its owner</option>
        </select>
      </label>
      {error ? <div className="banner banner--error">{(error as Error).message}</div> : null}
      {(members.data?.members ?? []).map((member) => (
        <div key={member.member} className="team-members__row">
          <span>{member.display_name}</span>
          {member.kind === "group" ? <span className="pill admin-pill">group</span> : null}
          {member.owner ? <span className="pill admin-pill">owner</span> : null}
          {member.added_by ? <span className="muted small">added by {member.added_by}</span> : null}
          {member.owner ? null : (
            <button
              className="btn btn--small btn--ghost"
              type="button"
              disabled={remove.isPending}
              onClick={() => remove.mutate(member.member)}
            >
              Remove
            </button>
          )}
        </div>
      ))}
      <form
        className="team-members__row"
        onSubmit={(event) => {
          event.preventDefault();
          if (email.trim()) add.mutate(email.trim(), { onSuccess: () => setEmail("") });
        }}
      >
        <input
          className="text-input text-input--small"
          placeholder="name@company.com or group:Sales"
          aria-label="Add a member or a group"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        <button className="btn btn--small" type="submit" disabled={add.isPending}>
          Add member
        </button>
      </form>
    </div>
  );
}

function lifetime(kb: KnowledgeBaseEntry): string {
  if (kb.kind === "configured") return "Lives with the region";
  if (kb.lifecycle === "purge_scheduled") {
    return `Being removed ${expiresIn(kb.purge_after) ?? "soon"}`;
  }
  if (kb.lifecycle === "archived") return "Archived (read-only)";
  if (kb.pinned) return "Pinned";
  const expires = expiresIn(kb.expires_at);
  return expires ? `Archived ${expires}` : "Until removed";
}

function open(id: string) {
  setActiveKnowledgeBase(id);
  // Back to the notebook, now reading the knowledge base just opened.
  window.location.assign("/");
}
