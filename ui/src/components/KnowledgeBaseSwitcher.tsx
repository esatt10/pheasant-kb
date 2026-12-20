import { FormEvent, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { getActiveKnowledgeBase, onKnowledgeBaseChanged, setActiveKnowledgeBase } from "../api/client";
import { expiresIn, knowledgeBases, type KnowledgeBaseEntry, type Visibility } from "../api/knowledgeBases";

const NEW = "__new__";
const WORKSPACE = "__workspace__";

/**
 * Which knowledge base this browser works in, in the top bar.
 *
 * Switching is one choice: the choice is kept in local storage, every request
 * from then on carries it (`api/client.ts`), and every cached answer is
 * dropped so each page reads the new knowledge base. Nothing reloads and no
 * page knows it happened. A region with no pooled knowledge base shows its
 * name as before, with "New knowledge base…" as the only other choice.
 *
 * "Workspace…" opens the workspace page, every knowledge
 * base side by side; it changes which one is open only when one is opened
 * there.
 */
export function KnowledgeBaseSwitcher({ fallbackName }: { fallbackName?: string }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [active, setActive] = useState(getActiveKnowledgeBase);
  const [creating, setCreating] = useState(false);
  const list = useQuery({
    queryKey: ["knowledge-bases"],
    queryFn: knowledgeBases.list,
    staleTime: 30_000,
    retry: false,
  });

  useEffect(() => onKnowledgeBaseChanged(() => setActive(getActiveKnowledgeBase())), []);

  // An older region has no /knowledge-bases: the name alone, as before.
  if (list.isError || !list.data) {
    return fallbackName ? (
      <span className="topbar__kb" title={fallbackName}>
        {fallbackName}
      </span>
    ) : null;
  }

  const { configured } = list.data;
  const entries = list.data.knowledge_bases.filter((entry) => entry.lifecycle !== "purged");
  const current = active || configured;

  function choose(id: string) {
    if (id === NEW) {
      setCreating(true);
      return;
    }
    if (id === WORKSPACE) {
      navigate("/workspace");
      return;
    }
    setActiveKnowledgeBase(id === configured ? null : id);
    // Every cached read belongs to the knowledge base it was asked of.
    void queryClient.resetQueries();
  }

  return (
    <>
      <select
        className="topbar__kb topbar__kb-switch"
        aria-label="Knowledge base"
        value={current}
        onChange={(event) => choose(event.target.value)}
      >
        {/* Short: a select is as wide as its longest option, and the top bar
            has to fit a 390px phone. */}
        <option value={WORKSPACE} title="Every knowledge base, side by side">
          Workspace…
        </option>
        {entries.map((entry) => (
          <option key={entry.id} value={entry.id}>
            {label(entry)}
          </option>
        ))}
        <option value={NEW}>New knowledge base…</option>
      </select>
      {creating ? (
        <NewKnowledgeBaseDialog
          onClose={() => setCreating(false)}
          onCreated={(entry) => {
            setCreating(false);
            choose(entry.id);
          }}
        />
      ) : null}
    </>
  );
}

function label(entry: KnowledgeBaseEntry): string {
  const name = entry.name;
  if (entry.lifecycle === "archived") return `${name} (archived)`;
  if (entry.lifecycle === "purge_scheduled") return `${name} (being removed)`;
  if (entry.kind === "task") {
    const expires = expiresIn(entry.lease_expires_at ?? entry.expires_at);
    return expires ? `⏱ ${name} (${expires})` : `⏱ ${name}`;
  }
  if (entry.kind === "composed" || entry.composition_mode === "reference") {
    return `◇ ${name}`;
  }
  const expires = entry.kind === "short" ? expiresIn(entry.expires_at) : null;
  // A lock says at a glance that not everyone in the region can open it.
  const shown = entry.visibility && entry.visibility !== "everyone" ? `🔒 ${name}` : name;
  return expires ? `${shown} (expires ${expires})` : shown;
}

/**
 * A knowledge base in the shared pool: a name, how long it lives, and what to
 * add at once. It costs the region no new compute, so it needs no approval.
 */
export function NewKnowledgeBaseDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (entry: KnowledgeBaseEntry) => void;
}) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [lifetime, setLifetime] = useState("0");
  const [sources, setSources] = useState("");
  const [visibility, setVisibility] = useState<Visibility>("everyone");
  const [members, setMembers] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const entry = await knowledgeBases.create({
        name: name.trim(),
        ttl_days: Number(lifetime),
        visibility,
        sources: sources
          .split("\n")
          .map((line) => line.trim())
          .filter(Boolean),
      });
      // Its creator owns it, so they can name its members straight away.
      const added = visibility === "members" ? members.split(/[\s,;]+/).filter(Boolean) : [];
      if (added.length) await knowledgeBases.setAccess(entry.id, { add_members: added });
      await queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
      onCreated(entry);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal modal--narrow" onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>New knowledge base</h2>
          <button className="btn btn--ghost btn--icon" type="button" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </header>
        <form className="admin-form" onSubmit={submit}>
          <label className="field">
            <span>Name</span>
            <input value={name} onChange={(event) => setName(event.target.value)} autoFocus required />
          </label>
          <label className="field">
            <span>Keep it</span>
            <select value={lifetime} onChange={(event) => setLifetime(event.target.value)}>
              <option value="0">Until I remove it</option>
              <option value="1">For a day</option>
              <option value="7">For a week</option>
              <option value="30">For a month</option>
            </select>
          </label>
          <label className="field">
            <span>Who can open it</span>
            <select value={visibility} onChange={(event) => setVisibility(event.target.value as Visibility)}>
              <option value="everyone">Everyone with access to this region</option>
              <option value="members">Me, the people I name and the Admins</option>
              <option value="owner">Only me and the Admins</option>
            </select>
          </label>
          {visibility === "members" ? (
            <label className="field">
              <span>Members (comma-separated)</span>
              <input
                value={members}
                placeholder="name@company.com, group:Sales"
                onChange={(event) => setMembers(event.target.value)}
              />
            </label>
          ) : null}
          <label className="field">
            <span>Add now (optional, one per line)</span>
            <textarea
              rows={3}
              value={sources}
              placeholder="A folder, a web page or a repository"
              onChange={(event) => setSources(event.target.value)}
            />
          </label>
          <p className="muted small admin-form__wide">
            It shares this region's indexer and search, so it is ready as soon as its sources sync. A
            short-lived one is archived when its time is up and can be restored.
          </p>
          <div
            className="admin-form__wide"
            style={{
              padding: "8px 10px",
              border: "1px solid var(--border)",
              borderRadius: 6,
              minWidth: 0,
              maxWidth: "100%",
              boxSizing: "border-box",
              whiteSpace: "normal",
              overflowWrap: "break-word",
            }}
          >
            <p className="small muted" style={{ margin: "0 0 6px", whiteSpace: "normal" }}>
              Want to combine existing indexed documents with zero duplication? Referencing keeps
              original source cursors intact (read-only membership rules), unlike copying.
            </p>
            <button
              className="btn btn--small"
              type="button"
              onClick={() => {
                onClose();
                navigate("/builder");
              }}
            >
              ◇ Reference existing knowledge (Knowledge Builder)
            </button>
          </div>
          {error ? <div className="banner banner--error admin-form__wide">{error}</div> : null}
          <div className="admin-form__wide">
            <button className="btn btn--primary" type="submit" disabled={busy || !name.trim()}>
              {busy ? "Creating…" : "Create and switch"}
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
