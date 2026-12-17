import { useQuery } from "@tanstack/react-query";
import { ApiError, api } from "../api/client";

/**
 * One entity as the reader may see it (`GET /entities`, MCP `get_entity`):
 * the name it is best known by, the other spellings it goes by, and the
 * documents that mention it, all filtered by the caller. An entity whose every
 * mention is in a document the reader cannot open answers 404, the same as one
 * that does not exist, so the card says only that there is nothing to show.
 */
export function EntityCard({
  id,
  onOpenFile,
  onClose,
}: {
  id: string;
  onOpenFile?: (source: string, path: string) => void;
  onClose?: () => void;
}) {
  const card = useQuery({
    queryKey: ["entity", id],
    queryFn: () => api.entity({ id }),
    retry: false,
  });
  return (
    <section className="entity-card" aria-label="Entity" data-entity={id}>
      <div className="entity-card__head">
        <span className="entity-card__title">
          {card.data ? card.data.entity.label : card.isLoading ? "Loading…" : "Entity"}
        </span>
        {onClose ? (
          <button type="button" className="btn btn--small btn--quiet btn--icon" aria-label="Close entity" onClick={onClose}>
            ✕
          </button>
        ) : null}
      </div>
      {card.error ? (
        <p className="muted small">
          {card.error instanceof ApiError && card.error.status === 404
            ? "Nothing about this entity that you can see."
            : (card.error as Error).message}
        </p>
      ) : null}
      {card.data ? <Body card={card.data} onOpenFile={onOpenFile} /> : null}
    </section>
  );
}

function Body({
  card,
  onOpenFile,
}: {
  card: NonNullable<Awaited<ReturnType<typeof api.entity>>>;
  onOpenFile?: (source: string, path: string) => void;
}) {
  const { entity, documents } = card;
  const others = entity.aliases.items.filter((alias) => alias !== entity.label);
  return (
    <>
      <p className="muted small entity-card__meta">
        {entity.type ? `${entity.type} · ` : ""}
        {entity.mentions} spelling{entity.mentions === 1 ? "" : "s"} across {documents.total} document
        {documents.total === 1 ? "" : "s"}
        {entity.sources.length ? ` in ${entity.sources.map((s) => s.source).join(", ")}` : ""}
        {entity.catching_up.length ? (
          <span className="state-chip state-chip--busy entity-card__chip" title="Links from these sources are still being drawn">
            catching up
          </span>
        ) : null}
      </p>
      {others.length ? (
        <div className="chip-row entity-card__aliases" aria-label="Also written as">
          {others.map((alias) => (
            <span key={alias} className="chip chip--mono">
              {alias}
            </span>
          ))}
          {entity.aliases.total > entity.aliases.items.length ? (
            <span className="muted small">+{entity.aliases.total - entity.aliases.items.length}</span>
          ) : null}
        </div>
      ) : null}
      {entity.related?.length ? (
        <div className="small">
          Mentioned together
          <ul>
            {entity.related.map((item) => (
              <li key={item.id}>
                {item.label} · {item.documents} document{item.documents === 1 ? "" : "s"}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <ul className="entity-card__docs">
        {documents.items.map((doc) => (
          <li key={doc.id}>
            {onOpenFile ? (
              <button type="button" className="link-button small" onClick={() => onOpenFile(doc.source, doc.path)}>
                {doc.path}
              </button>
            ) : (
              <span className="small">{doc.path}</span>
            )}
            <span className="muted small"> · {doc.source}</span>
          </li>
        ))}
      </ul>
      {documents.total > documents.items.length ? (
        <p className="muted small">{documents.total - documents.items.length} more documents.</p>
      ) : null}
    </>
  );
}

/** The entities a node mentions, as chips that open their card. */
export function EntityChips({
  entities,
  onPick,
}: {
  entities: { id: string; label: string }[];
  onPick: (id: string) => void;
}) {
  if (!entities.length) return null;
  return (
    <div className="chip-row entity-chips" aria-label="Entities mentioned">
      {entities.map((entity) => (
        <button key={entity.id} type="button" className="chip" onClick={() => onPick(entity.id)} title={entity.id}>
          {entity.label}
        </button>
      ))}
    </div>
  );
}
