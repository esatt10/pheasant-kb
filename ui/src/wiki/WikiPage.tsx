import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { request, saveDownload } from "../api/client";
import { Button, Field, NumberInput, TextInput, serviceErrorMessage } from "../components/form";
import { PickItem, itemMark, useOpenItem } from "../agent/OpenItem";
import { HeldQueue } from "./HeldQueue";
import { PageView } from "./PageView";
import {
  asideSays,
  estimateSays,
  kindSays,
  roomFor,
  statusSays,
  type BuildEstimate,
  type WikiEntry,
  type WikiIndex,
  type WikiStatus,
} from "./wikiModel";
import "./wiki.css";

export function WikiPage() {
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [typed, setTyped] = useState("");
  const slug = params.get("page");
  const held = params.get("view") === "held";
  useOpenItem("wiki_page", held ? null : slug);
  const index = useQuery({
    queryKey: ["wiki"],
    queryFn: () => request<WikiIndex>("/kb/-/wiki"),
    refetchInterval: (query) => {
      const wiki = query.state.data?.wiki;
      return wiki && (wiki.state === "running" || wiki.waiting) ? 4_000 : 60_000;
    },
  });
  const refresh = () => client.invalidateQueries({ queryKey: ["wiki"] });
  const download = useMutation({ mutationFn: () => saveDownload("/kb/-/wiki/export", "wiki.zip") });
  const pages = index.data?.pages ?? [];
  const aside = index.data?.set_aside ?? [];
  const found = useMemo(() => matching(pages, typed), [pages, typed]);
  const wiki = index.data?.wiki;
  const open = (page: string | null) => setParams(page ? { page } : {});
  useEffect(() => {
    if (slug) document.querySelector(".wiki__read")?.scrollIntoView({ block: "start" });
  }, [slug]);

  return (
    <div className={slug ? "page wiki wiki--reading" : "page wiki"}>
      <header className="page__header">
        <div>
          <h1>Wiki</h1>
          <p className="muted" role="status">{wiki ? statusSays(wiki) : index.isError ? "" : "Loading…"}</p>
        </div>
        {pages.length ? (
          <Button size="small" disabled={download.isPending} onClick={() => download.mutate()}>
            {download.isPending ? "Preparing…" : "Download"}
          </Button>
        ) : null}
      </header>
      {index.isError ? <p className="error" role="alert">{serviceErrorMessage(index.error)}</p> : null}
      {download.isError ? <p className="error" role="alert">{serviceErrorMessage(download.error)}</p> : null}
      {wiki && !wiki.enabled && wiki.can_manage ? (
        <p><Link to="/admin?tab=wiki">Open the wiki settings</Link></p>
      ) : null}
      {wiki?.enabled && wiki.can_manage ? <Work wiki={wiki} onDone={refresh} /> : null}
      {wiki?.enabled && wiki.can_edit && wiki.held ? (
        <p className="wiki__held-link">
          <Button size="small" aria-pressed={held} onClick={() => setParams(held ? {} : { view: "held" })}>
            {held ? "Back to the pages" : `${wiki.held} waiting for a steward`}
          </Button>
        </p>
      ) : null}
      {held ? <HeldQueue onDone={refresh} /> : null}
      {!held && pages.length ? (
        <div className={`wiki__columns${slug ? " wiki__columns--open" : ""}`}>
          <nav className="wiki__list" aria-label="Pages">
            <Field label="Find a page">
              <TextInput type="search" value={typed} onChange={(event) => setTyped(event.target.value)} />
            </Field>
            <ul>
              {found.map((page) => (
                <li key={page.slug} {...itemMark("wiki_page", page.slug)}>
                  <PickItem kind="wiki_page" id={page.slug} name={page.title} />
                  <Button
                    variant="plain"
                    className="wiki__entry"
                    aria-current={page.slug === slug ? "page" : undefined}
                    onClick={() => open(page.slug)}
                  >
                    <span className="wiki__title">{page.title}</span>
                    <span className="muted small">
                      {kindSays(page.kind)} · {page.documents} {page.documents === 1 ? "document" : "documents"}
                    </span>
                    {page.summary ? <span className="wiki__summary small">{page.summary}</span> : null}
                  </Button>
                </li>
              ))}
            </ul>
            {found.length ? null : <p className="muted">No page has those words.</p>}
          </nav>
          <div className="wiki__read">
            {slug ? (
              <PageView
                key={slug}
                slug={slug}
                canEdit={Boolean(wiki?.can_edit)}
                canRemove={Boolean(wiki?.can_manage)}
                onOpen={open}
                onChanged={refresh}
              />
            ) : (
              <p className="muted wiki__hint">Pick a page to read it.</p>
            )}
          </div>
        </div>
      ) : null}
      {!held && !slug && aside.length ? <Aside pages={aside} onDone={refresh} /> : null}
    </div>
  );
}

function Aside({ pages, onDone }: { pages: { slug: string; title: string }[]; onDone: () => void }) {
  const pin = useMutation({
    mutationFn: (slug: string) =>
      request(`/kb/-/wiki/${slug}`, { method: "PATCH", body: JSON.stringify({ plan: "pin" }) }),
    onSuccess: onDone,
  });
  return (
    <details className="wiki__aside">
      <summary>{asideSays(pages.length)}</summary>
      <p className="muted small">Other topics matter more here now. Pin one to bring its page back and keep it.</p>
      <ul>
        {pages.map((page) => (
          <li key={page.slug}>
            <span>{page.title}</span>
            <Button size="small" aria-label={`Pin ${page.title}`} disabled={pin.isPending} onClick={() => pin.mutate(page.slug)}>
              Pin
            </Button>
          </li>
        ))}
      </ul>
      {pin.isError ? <p className="error" role="alert">{serviceErrorMessage(pin.error)}</p> : null}
    </details>
  );
}

function matching(pages: WikiEntry[], typed: string): WikiEntry[] {
  const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return pages;
  return pages.filter((page) => {
    const text = `${page.title} ${page.kind} ${page.summary ?? ""}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

function Work({ wiki, onDone }: { wiki: WikiStatus; onDone: () => void }) {
  const [told, setTold] = useState<BuildEstimate | null>(null);
  const [most, setMost] = useState("");
  const post = <T,>(path: string, body: object) =>
    request<T>(`/kb/-/wiki/${path}`, { method: "POST", body: JSON.stringify(body) });
  const estimate = useMutation({
    mutationFn: () => post<BuildEstimate>("compile", {}),
    onSuccess: (found) => {
      setTold(found);
      setMost(String(roomFor(found)));
    },
  });
  const build = useMutation({
    mutationFn: () => post<BuildEstimate>("compile", { limit: Number(most) }),
    onSuccess: () => {
      setTold(null);
      onDone();
    },
  });
  const pause = useMutation({
    mutationFn: () => post("pause", { paused: wiki.state !== "paused" }),
    onSuccess: onDone,
  });
  const failed = estimate.error ?? build.error ?? pause.error;
  return (
    <section className="wiki__work" aria-label="The wiki's work">
      <div className="button-row">
        <Button size="small" disabled={estimate.isPending} onClick={() => estimate.mutate()}>
          {estimate.isPending ? "Counting…" : "Write missing pages"}
        </Button>
        <Button size="small" disabled={pause.isPending} onClick={() => pause.mutate()}>
          {wiki.state === "paused" ? "Resume" : "Pause"}
        </Button>
        <Link className="btn btn--small" to="/admin?tab=wiki">Settings</Link>
      </div>
      {told ? (
        <div className="fixcard wiki__build" role="group" aria-label="Write missing pages">
          <p>{estimateSays(told)}</p>
          {told.pages && told.cost !== null ? (
            <Field label="It may cost at most, in dollars">
              <NumberInput min={0} step={0.05} value={most} onChange={(event) => setMost(event.target.value)} />
            </Field>
          ) : null}
          <div className="fixcard__actions">
            {told.pages && told.cost !== null ? (
              <Button size="small" variant="primary" disabled={build.isPending || !(Number(most) > 0)} onClick={() => build.mutate()}>
                {build.isPending ? "Starting…" : "Write them"}
              </Button>
            ) : null}
            <Button size="small" onClick={() => setTold(null)}>Not now</Button>
          </div>
        </div>
      ) : null}
      {failed ? <p className="error" role="alert">{serviceErrorMessage(failed)}</p> : null}
    </section>
  );
}
