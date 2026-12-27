import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "../api/client";
import type { CatalogModel } from "../api/types";
import { PricesSection } from "./PricesSection";
import { Button } from "../components/form";

export function ModelsPanel() {
  const queryClient = useQueryClient();
  const catalog = useQuery({
    queryKey: ["models"],
    queryFn: api.models,
    refetchInterval: (query) => (query.state.data?.embedding.state === "reindex_pending" ? 5000 : false),
  });
  const select = useMutation({
    mutationFn: (id: string) => api.selectEmbedding(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["models"] }),
  });

  if (catalog.isLoading) return <p className="muted small">Loading…</p>;
  if (catalog.isError)
    return <div className="banner banner--error">{(catalog.error as Error).message}</div>;
  const data = catalog.data!;
  const pending = data.embedding.state === "reindex_pending";
  const building = data.embedding.spaces?.building ?? null;
  const previous = data.embedding.spaces?.previous ?? null;
  const serving = data.embedding.spaces?.serving ?? null;
  const named = (id: string | null | undefined) =>
    data.embeddings.find((model) => model.id === id)?.label ?? id ?? "";
  const status = (id: string, active: boolean) => {
    if (building && id === serving) return "answering";
    if (active) return building ? "being built" : pending ? "in force · re-embedding" : "in force";
    return id === previous?.embedding ? "kept" : "";
  };

  return (
    <>
      <section className="section">
        <h2 className="section__title">Embedding model</h2>
        <p className="muted small">
          One embedding model indexes and searches the whole knowledge base. Switching re-embeds
          every passage already indexed (no source is read again), which takes time and costs one
          embedding call per passage. The current model keeps answering until the new index is
          complete.
        </p>
        {building ? (
          <div
            className={building.state === "failed" ? "banner banner--error" : "banner banner--warn"}
            role="status"
          >
            {building.state === "failed" ? (
              <>
                <strong>{named(building.embedding)}</strong> did not take over.{" "}
                {building.note ? `${building.note} ` : ""}
              </>
            ) : (
              <>
                Indexing with <strong>{named(building.embedding)}</strong>:{" "}
                {building.built.toLocaleString()} of {building.expected.toLocaleString()} passages.{" "}
              </>
            )}
            <strong>{named(serving)}</strong> is still answering.
          </div>
        ) : pending ? (
          <div className="banner banner--warn">
            Re-embedding with <strong>{named(data.embedding.active)}</strong>. Semantic search is
            partial until it finishes.
          </div>
        ) : null}
        {previous && !building ? (
          <p className="muted small">
            The <strong>{named(previous.embedding)}</strong> index is kept
            {previous.kept_until ? ` until ${new Date(previous.kept_until).toLocaleString()}` : ""}.
            Switching back reuses it.
          </p>
        ) : null}
        {select.isError ? (
          <div className="banner banner--error">{(select.error as Error).message}</div>
        ) : null}
        {data.embeddings.length ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>Vector width</th>
                  <th>Status</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {data.embeddings.map((model) => (
                  <tr key={model.id}>
                    <td>
                      {model.label}
                      {model.description ? (
                        <div className="muted small">{model.description}</div>
                      ) : null}
                    </td>
                    <td>{model.dimensions ?? "native"}</td>
                    <td>
                      {status(model.id, model.active) ? (
                        <span className={model.active ? "pill pill--accent" : "pill"}>
                          {status(model.id, model.active)}
                        </span>
                      ) : !model.available ? (
                        <span className="pill pill--warn">no credential here</span>
                      ) : null}
                    </td>
                    <td className="admin-actions">
                      {!model.active && data.embedding.can_change ? (
                        <Button
                          size="small"
                          disabled={
                            select.isPending ||
                            (pending && !(building && model.id === serving)) ||
                            !model.available
                          }
                          onClick={() => {
                            if (
                              window.confirm(
                                building && model.id === serving
                                  ? `Keep ${model.label} and stop building the other index?`
                                  : `Switch the embedding model to ${model.label}? Passages it has not embedded yet will be embedded.`,
                              )
                            )
                              select.mutate(model.id);
                          }}
                        >
                          {building && model.id === serving ? "Keep this" : "Switch to this"}
                        </Button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted small">
            This region indexes with one configured model
            {data.embedding.model ? ` (${data.embedding.model})` : ""}; its deployment lists no
            others to switch to.
          </p>
        )}
      </section>

      <ModelList
        title="Answering models"
        note="Write the answers. The default answers everyone unless they choose another in the composer's model dialog."
        kind="chat"
        models={data.chat}
        selectable={data.selectable}
        current={data.default_chat}
        provisioned={data.deployment_defaults?.chat ?? null}
        canSet={Boolean(data.can_set_defaults)}
      />
      <ModelList
        title="Judgement models"
        note="Grade whether the evidence is enough, whether an answer is supported, and pick the answering model in Automatic."
        kind="decision"
        models={data.decisions}
        selectable={data.selectable}
        current={data.default_decision}
        provisioned={data.deployment_defaults?.decision ?? null}
        canSet={Boolean(data.can_set_defaults)}
      />
      <PricesSection />
    </>
  );
}

export function operatorOnly(error: unknown): boolean {
  return error instanceof ApiError && error.code === "OPERATOR_REQUIRED";
}

function ModelList({
  title,
  note,
  kind,
  models,
  selectable,
  current,
  provisioned,
  canSet,
}: {
  title: string;
  note: string;
  kind: "chat" | "decision";
  models: CatalogModel[];
  selectable: boolean;
  current: string | null;
  provisioned: string | null;
  canSet: boolean;
}) {
  const queryClient = useQueryClient();
  const choose = useMutation({
    mutationFn: (id: string | null) => api.setDefaultModels({ [kind]: id }),
    onSuccess: (data) => queryClient.setQueryData(["models"], data),
  });
  if (!models.length) return null;
  const label = (id: string | null) => models.find((model) => model.id === id)?.label ?? id;
  const changed = Boolean(provisioned && current && current !== provisioned);
  return (
    <section className="section">
      <h2 className="section__title">{title}</h2>
      <p className="muted small">
        {note} {selectable ? "" : "Per-question choice is off: everyone gets the default."} Adding or
        removing a model is the operator's change to the deployment.
      </p>
      {changed ? (
        <div className="banner banner--info admin-default-note">
          <span>
            <strong>{label(current)}</strong> is the default, chosen here; the deployment provisioned{" "}
            <strong>{label(provisioned)}</strong>.
          </span>
          {canSet ? (
            <Button
              size="small"
              disabled={choose.isPending}
              onClick={() => choose.mutate(null)}
            >
              Restore deployment default
            </Button>
          ) : null}
        </div>
      ) : null}
      {choose.isError ? (
        <div className="banner banner--error">{(choose.error as Error).message}</div>
      ) : null}
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>Model</th>
              <th>Maker</th>
              <th>Status</th>
              {canSet ? <th /> : null}
            </tr>
          </thead>
          <tbody>
            {models.map((model) => (
              <tr key={model.id}>
                <td>
                  {model.label}
                  {model.description ? <div className="muted small">{model.description}</div> : null}
                </td>
                <td>{model.family ?? ""}</td>
                <td>
                  {model.default ? <span className="pill pill--accent">default</span> : null}
                  {!model.available ? <span className="pill pill--warn">no credential here</span> : null}
                </td>
                {canSet ? (
                  <td className="admin-actions">
                    {!model.default ? (
                      <Button
                        size="small"
                        disabled={choose.isPending || !model.available}
                        title={
                          model.available
                            ? `Answer with ${model.label} by default, for everyone in this knowledge base`
                            : "This process holds no credential for it"
                        }
                        onClick={() => choose.mutate(model.id)}
                      >
                        Make default
                      </Button>
                    ) : null}
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
