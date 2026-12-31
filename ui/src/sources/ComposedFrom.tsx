import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { serviceErrorMessage } from "../components/form";
import { builderHref, compositionSummary, originsLine, selectorLabel } from "./composed";

export function ComposedFrom({ id }: { id: string }) {
  const composition = useQuery({
    queryKey: ["knowledge-base-overview", id],
    queryFn: api.compositionOverview,
    retry: false,
  });
  const view = composition.data;
  return (
    <section className="composed-from" aria-labelledby="composed-from-heading">
      <h2 id="composed-from-heading">Composed from</h2>
      {composition.isError ? (
        <p className="error small" role="alert">{serviceErrorMessage(composition.error)}</p>
      ) : null}
      {view ? (
        <>
          <p className="composed-from__origins">
            {view.origins.length
              ? view.origins.map((origin) => <span className="pill" key={origin}>{origin}</span>)
              : <span className="muted small">{originsLine(view.origins)}</span>}
          </p>
          <p className="muted small">{compositionSummary(view)}</p>
          {view.selectors.length ? (
            <ul className="composed-from__selectors small">
              {view.selectors.map((selector, index) => (
                <li key={index} className="mono">{selectorLabel(selector)}</li>
              ))}
            </ul>
          ) : null}
        </>
      ) : composition.isError ? null : (
        <p className="muted small"><span className="spinner" /> Loading the composition…</p>
      )}
      <Link className="btn btn--small" data-permission="knowledge.build" to={builderHref(id)}>Open in Builder</Link>
    </section>
  );
}
