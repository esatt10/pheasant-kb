import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ProgressBar, formatDuration } from "@pheasant/ui/components/SyncProgress";
import { gtmApi } from "./api";
import type { GtmCatalogActivity, GtmResearchCompany } from "./types";

/** How long a finished pass's summary stays on the page. */
const RECENT_SECONDS = 15 * 60;

function ago(at: number, now: number): string {
  const seconds = Math.max(0, now - at);
  return seconds < 5 ? "just now" : `${formatDuration(seconds)} ago`;
}

function searchText(company: GtmResearchCompany): string | null {
  const searches = company.web_searches;
  if (!searches) return null;
  if (searches.unavailable && !searches.searches) return "web search unavailable";
  if (!searches.searches) return null;
  return `${searches.searches} web ${searches.searches === 1 ? "search" : "searches"}`;
}

function CompanyLine({ source, company, now }: { source: string; company: GtmResearchCompany; now: number }) {
  const pages = company.pages_read || company.page_attempts
    ? `${company.pages_read} of ${company.page_attempts} pages read`
    : null;
  const notes = [pages, searchText(company), `${formatDuration(company.elapsed_seconds)} so far`].filter(Boolean);
  return <li>
    <Link to={`/gtm?catalog=${encodeURIComponent(source)}&company=${encodeURIComponent(company.company_id)}`}>
      {company.company_id}
    </Link>{" "}
    <strong>{company.stage_label}</strong>
    {company.step ? <span className="muted"> · {company.step}</span> : null}
    <div className="muted small">
      {notes.join(" · ")}
      {company.waiting_until && company.waiting_until > now
        ? ` · waiting ${formatDuration(company.waiting_until - now)} before reading this site again`
        : null}
    </div>
  </li>;
}

function outcomeText(activity: GtmCatalogActivity): string {
  const counts = activity.counts;
  const parts = [
    counts.published ? `${counts.published} published` : "",
    counts.unchanged ? `${counts.unchanged} unchanged` : "",
    counts.failed ? `${counts.failed} failed` : "",
    counts.stopped ? `${counts.stopped} stopped` : "",
    counts.interrupted ? `${counts.interrupted} interrupted` : "",
  ].filter(Boolean);
  return parts.join(", ");
}

/** Whether the catalog's research is running, how far along it is, and a way to stop it. */
export function GtmResearchActivity({ source }: { source: string }) {
  const queryClient = useQueryClient();
  const activity = useQuery({
    queryKey: ["gtm-catalog", source, "activity"],
    queryFn: () => gtmApi.readGtmActivity(source),
    refetchInterval: (query) => {
      const state = query.state.data?.state;
      return state === "running" || state === "stopping" ? 2000 : 15000;
    },
  });
  const stop = useMutation({
    mutationFn: () => gtmApi.stopGtmResearch(source),
    onSuccess: (result) => {
      queryClient.setQueryData(["gtm-catalog", source, "activity"], result.activity);
      queryClient.invalidateQueries({ queryKey: ["gtm-catalog", source, "standing"] });
    },
  });
  const data = activity.data;
  if (!data) return activity.error ? <p className="error" role="alert">{activity.error.message}</p> : null;
  const now = data.read_at;
  const pass = data.pass;
  const active = data.state === "running" || data.state === "stopping";
  const recent = pass?.ended_at != null && now - pass.ended_at < RECENT_SECONDS;
  if (!active && data.state !== "waiting" && !recent) return null;
  const counts = data.counts;
  const fraction = counts.total ? counts.done / counts.total : null;
  const searches = data.web_searches.searches;

  return <section className="gtm-activity" aria-label="Research activity" aria-live="polite">
    <div className="gtm-activity__head">
      <div>
        {active ? <span className="spinner" /> : null}{" "}
        <strong>
          {data.state === "running"
            ? `Researching: ${counts.done} of ${counts.total} ${counts.total === 1 ? "company" : "companies"} done`
            : data.state === "stopping"
              ? "Stopping: the running research ends at its next step"
              : data.state === "waiting"
                ? `${counts.waiting} ${counts.waiting === 1 ? "company is" : "companies are"} waiting to be researched`
                : pass?.stopped
                  ? `Research stopped ${ago(pass.ended_at!, now)}`
                  : `Research finished ${ago(pass!.ended_at!, now)}`}
        </strong>
        {pass && active ? <span className="muted small">
          {" "}· {formatDuration(pass.elapsed_seconds ?? 0)} elapsed
          {pass.runner ? ` · run by the ${pass.runner}` : ""}
        </span> : null}
      </div>
      {active || data.state === "waiting" ? <button className="btn btn--small" data-permission="sources.manage"
        disabled={stop.isPending || data.state === "stopping"} onClick={() => stop.mutate()}>
        {stop.isPending ? "Stopping…" : "Stop research"}
      </button> : null}
    </div>
    {active ? <ProgressBar fraction={fraction} active={data.state === "running"} compact /> : null}
    {data.companies.length ? <ul className="gtm-activity__companies">
      {data.companies.map((company) => <CompanyLine key={company.company_id} source={source} company={company} now={now} />)}
    </ul> : null}
    <p className="muted small">
      {[
        outcomeText(data),
        counts.waiting && data.state !== "waiting" ? `${counts.waiting} waiting` : "",
        searches ? `${searches} web ${searches === 1 ? "search" : "searches"} this pass` : "",
        data.last_activity ? `last: ${data.last_activity.company_id} ${data.last_activity.text} (${ago(data.last_activity.at, now)})` : "",
      ].filter(Boolean).join(" · ")}
    </p>
    {pass?.stopped && !active ? <p className="muted small">
      Stopped companies keep what they read, and their research resumes the next time you refresh them.
    </p> : null}
    {stop.error ? <p className="error" role="alert">{stop.error.message}</p> : null}
  </section>;
}
