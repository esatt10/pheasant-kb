import { useMutation, useQuery } from "@tanstack/react-query";
import { PickItem, itemMark } from "../agent/OpenItem";
import { request } from "../api/client";
import { Button, serviceErrorMessage } from "../components/form";
import type { HeldPage } from "./wikiModel";

export function HeldQueue({ onDone }: { onDone: () => void }) {
  const queue = useQuery({
    queryKey: ["wiki", "held"],
    queryFn: () => request<{ held: HeldPage[] }>("/kb/-/wiki/held"),
  });
  const decide = useMutation({
    mutationFn: ({ page, publish }: { page: HeldPage; publish: boolean }) =>
      request(`/kb/-/wiki/${encodeURIComponent(page.slug)}`, {
        method: "PATCH",
        body: JSON.stringify({ publish, revision: page.revision }),
      }),
    onSettled: onDone,
  });
  const held = queue.data?.held ?? [];
  return (
    <section aria-label="Waiting for a steward" className="wiki__queue">
      <h2>Waiting for a steward</h2>
      {queue.isError ? <p className="error" role="alert">{serviceErrorMessage(queue.error)}</p> : null}
      {decide.isError ? <p className="error" role="alert">{serviceErrorMessage(decide.error)}</p> : null}
      {queue.data && !held.length ? <p className="muted">Nothing is waiting.</p> : null}
      {held.map((page) => (
        <article key={page.slug} className="fixcard" aria-label={page.title} {...itemMark("wiki_page", page.slug)}>
          <h3><PickItem kind="wiki_page" id={page.slug} name={page.title} />{page.title}</h3>
          <p className="muted">
            {page.why} {page.new_page ? "Nobody else sees this page yet." : "Readers see the old version until you decide."}
          </p>
          <Lines label="New" lines={page.added} />
          <Lines label="No longer there" lines={page.removed} />
          <div className="fixcard__actions">
            <Button size="small" variant="primary" disabled={decide.isPending} onClick={() => decide.mutate({ page, publish: true })}>
              Publish
            </Button>
            <Button size="small" disabled={decide.isPending} onClick={() => decide.mutate({ page, publish: false })}>
              {page.new_page ? "Drop this page" : "Keep the old version"}
            </Button>
          </div>
        </article>
      ))}
    </section>
  );
}

function Lines({ label, lines }: { label: string; lines: string[] }) {
  if (!lines.length) return null;
  return (
    <div className="wiki__lines">
      <strong className="small">{label}</strong>
      <ul>{lines.map((line) => <li key={line}>{line}</li>)}</ul>
    </div>
  );
}
