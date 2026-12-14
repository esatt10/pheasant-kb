import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  knowledgeBases,
  type AccessChange,
  type KnowledgeBaseAccess,
  type KnowledgeBaseAccessEntry,
  type Visibility,
} from "../api/knowledgeBases";

/**
 * Who can open what, on one screen (`GET /knowledge-bases/access`, MCP
 * `list_knowledge_bases(access=true)`). Each knowledge base says in words who
 * can open it and warns when a setting locks out more people than intended
 * (members-only with no members, owner-only owned by the shared token). Its
 * visibility, owner and members change in one call (`PUT
 * /knowledge-bases/{kb}/access`, MCP `manage_knowledge_base(set_access)`),
 * applied whole or not at all. An Admin also sees each person and group and
 * what they can open, so "can Dana see kb-shared?" is one look.
 */
export function KnowledgeBaseAccessPanel() {
  const access = useQuery({ queryKey: ["knowledge-bases", "access"], queryFn: knowledgeBases.access, retry: false });
  if (access.isLoading) return <p className="muted small">Loading…</p>;
  if (access.isError) {
    return <div className="banner banner--error">{(access.error as Error).message}</div>;
  }
  const data = access.data!;
  return (
    <section className="section kb-access">
      <h2 className="section__title">Who can open what</h2>
      <p className="muted small">
        Sharing in Drive or SharePoint still decides which documents each person sees inside a knowledge base.
        {data.warnings ? ` ${data.warnings} setting${data.warnings === 1 ? "" : "s"} below may need a look.` : ""}
      </p>
      <div className="kb-access__list">
        {data.knowledge_bases.map((kb) => (
          <AccessCard key={kb.id} kb={kb} visibilities={data.visibilities} />
        ))}
      </div>
      {data.people ? <People data={data} /> : null}
    </section>
  );
}

function AccessCard({
  kb,
  visibilities,
}: {
  kb: KnowledgeBaseAccessEntry;
  visibilities: KnowledgeBaseAccess["visibilities"];
}) {
  const queryClient = useQueryClient();
  const [member, setMember] = useState("");
  const [owner, setOwner] = useState("");
  const change = useMutation({
    mutationFn: (body: AccessChange) => knowledgeBases.setAccess(kb.id, body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] }),
  });
  const busy = change.isPending;
  return (
    <div className="card kb-access__card">
      <div className="kb-access__head">
        <strong>{kb.name}</strong>
        {kb.kind === "configured" ? <span className="pill admin-pill">the region's own</span> : null}
        {kb.lifecycle && kb.lifecycle !== "active" ? <span className="pill admin-pill">{kb.lifecycle}</span> : null}
      </div>
      <p className="small">{kb.who_can_open}</p>
      {kb.warnings.map((warning) => (
        <div key={warning} className="banner banner--warn small">
          {warning}
        </div>
      ))}
      {change.isError ? <div className="banner banner--error">{(change.error as Error).message}</div> : null}
      {!kb.can_change ? (
        <p className="muted small">
          {kb.change_with ? `Changed through ${kb.change_with}.` : "Only its owner or an Admin can change this."}
          {kb.owner ? ` Owner: ${kb.owner}.` : ""}
        </p>
      ) : (
        <div className="team-members">
          <label className="team-members__row">
            <span className="muted small">Who can open it</span>
            <select
              className="text-input text-input--small"
              value={kb.visibility}
              disabled={busy}
              aria-label={`Who can open ${kb.name}`}
              onChange={(event) => change.mutate({ visibility: event.target.value as Visibility })}
            >
              {visibilities.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.who_can_open}
                </option>
              ))}
            </select>
          </label>
          <form
            className="team-members__row"
            onSubmit={(event) => {
              event.preventDefault();
              if (owner.trim()) change.mutate({ owner: owner.trim() }, { onSuccess: () => setOwner("") });
            }}
          >
            <span className="muted small">Owner: {kb.owner ?? "none"}</span>
            <input
              className="text-input text-input--small"
              placeholder="name@company.com"
              aria-label={`New owner of ${kb.name}`}
              value={owner}
              onChange={(event) => setOwner(event.target.value)}
            />
            <button className="btn btn--small" type="submit" disabled={busy || !owner.trim()}>
              Hand over
            </button>
          </form>
          <div className="team-members__row">
            <span className="muted small">Members</span>
            {kb.members.length === 0 ? <span className="muted small">none</span> : null}
            {kb.members.map((m) => (
              <span key={m.member} className="pill kb-access__member">
                {m.display_name}
                {m.kind === "group" ? " (group)" : ""}
                <button
                  className="btn btn--small btn--ghost"
                  type="button"
                  disabled={busy}
                  aria-label={`Remove ${m.display_name} from ${kb.name}`}
                  onClick={() => change.mutate({ remove_members: [m.member] })}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
          <form
            className="team-members__row"
            onSubmit={(event) => {
              event.preventDefault();
              // Several at once: commas or spaces between them.
              const added = member.split(/[\s,;]+/).filter(Boolean);
              if (added.length) change.mutate({ add_members: added }, { onSuccess: () => setMember("") });
            }}
          >
            <input
              className="text-input text-input--small"
              placeholder="name@company.com, group:Sales"
              aria-label={`Add members to ${kb.name}`}
              value={member}
              onChange={(event) => setMember(event.target.value)}
            />
            <button className="btn btn--small" type="submit" disabled={busy || !member.trim()}>
              Add
            </button>
          </form>
        </div>
      )}
    </div>
  );
}

function People({ data }: { data: KnowledgeBaseAccess }) {
  const names = new Map(data.knowledge_bases.map((kb) => [kb.id, kb.name]));
  const people = data.people ?? [];
  if (!people.length) return null;
  return (
    <>
      <h3 className="section__title">People and groups</h3>
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>Who</th>
              <th>Region role</th>
              <th>Can open</th>
            </tr>
          </thead>
          <tbody>
            {people.map((person) => (
              <tr key={person.person}>
                <td>
                  {person.person}
                  {person.kind === "group" ? <span className="pill admin-pill">group</span> : null}
                </td>
                <td>
                  {person.region_role ??
                    (person.needs_region_access ? (
                      <span className="muted small">none: grant access before they can sign in</span>
                    ) : (
                      "—"
                    ))}
                </td>
                <td>{person.knowledge_bases.map((id) => names.get(id) ?? id).join(", ") || "nothing yet"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
