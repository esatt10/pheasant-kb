import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "../api/client";
import type { ArtifactSummary } from "../api/types";
import { trackWrite } from "../state/receipts";
import { useSession } from "../state/session";
import { EXPORTS } from "../drafts/model";
import { artifactFolder } from "./folders";
import { WikiGroup } from "./WikiGroup";
import { itemMark, useOpenItem, useSelectedItems } from "../agent/OpenItem";
import { Button, Checkbox, Field, NumberInput, TextInput, serviceErrorMessage } from "../components/form";

export const ARTIFACTS_SOURCE = "artifacts";
export const SEARCH_DEBOUNCE_MS = 250;
export const SEARCH_HINT = "Use * for any run of characters and ? for one character.";

export function ArtifactsPanel({
  selectedId,
  onSelect,
}: {
  selectedId: string | null;
  onSelect: (id: string | null) => void;
}) {
  useOpenItem("report", selectedId);
  if (selectedId) return <ArtifactViewer id={selectedId} onBack={() => onSelect(null)} />;
  return <ArtifactList onSelect={onSelect} />;
}

function ArtifactSettingsBar() {
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: ["artifact-settings"], queryFn: api.artifactSettings, staleTime: 30_000 });
  const [open, setOpen] = useState(false);
  const change = useMutation({
    mutationFn: api.configureArtifacts,
    onSuccess: (data) => queryClient.setQueryData(["artifact-settings"], data),
  });
  const current = settings.data?.settings;
  if (!current) return null;
  const number = (key: "index_interval_seconds" | "retention_days" | "job_retention_days", value: string) => {
    const parsed = Number.parseInt(value, 10);
    if (Number.isFinite(parsed) && parsed >= 0 && parsed !== current[key]) change.mutate({ [key]: parsed });
  };
  return (
    <div className="artifacts__settings">
      <label className="artifacts__switch" title="Keep every composed answer the moment it is written">
        <Checkbox data-permission="artifacts.manage"
          checked={current.auto_save}
          disabled={change.isPending}
          onChange={(event) => change.mutate({ auto_save: event.target.checked })}
        />
        Auto-save composed answers
      </label>
      <Button size="small" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? "Hide settings" : "Settings"}
      </Button>
      {open ? (
        <div className="artifacts__settings-detail small">
          <label title="Start the artifacts sync as soon as something is saved">
            <Checkbox data-permission="artifacts.manage"
              checked={current.index_on_save}
              onChange={(event) => change.mutate({ index_on_save: event.target.checked })}
            />{" "}
            Index right after saving
          </label>
          <label>
            Also index every{" "}
            <NumberInput plain data-permission="artifacts.manage"
              min={0}
              defaultValue={Math.round(current.index_interval_seconds / 60)}
              onBlur={(event) => number("index_interval_seconds", String(Number(event.target.value) * 60))}
            />{" "}
            min
          </label>
          <label title="Hold artifact indexing while content sources sync">
            <Checkbox data-permission="artifacts.manage"
              checked={current.yield_to_content}
              onChange={(event) => change.mutate({ yield_to_content: event.target.checked })}
            />{" "}
            Give way to content syncs
          </label>
          <label>
            Archive drafts after{" "}
            <NumberInput plain data-permission="artifacts.manage"
              min={0}
              defaultValue={current.retention_days}
              onBlur={(event) => number("retention_days", event.target.value)}
            />{" "}
            days (0 keeps)
          </label>
          <label>Keep finished jobs for <NumberInput plain data-permission="artifacts.manage" min={0}
            defaultValue={current.job_retention_days}
            onBlur={event => number("job_retention_days", event.target.value)} /> days (0 keeps)</label>
          <label>
            <Checkbox data-permission="artifacts.manage"
              checked={current.enabled}
              onChange={(event) => change.mutate({ enabled: event.target.checked })}
            />{" "}
            Saving enabled
          </label>
          {settings.data?.updated_by ? (
            <span className="muted">Last changed by {settings.data.updated_by}</span>
          ) : null}
          {change.isError ? <span className="error">{(change.error as Error).message}</span> : null}
        </div>
      ) : null}
    </div>
  );
}

function ArtifactList({ onSelect }: { onSelect: (id: string) => void }) {
  const navigate = useNavigate();
  const [archived, setArchived] = useState(false);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [names, setNames] = useState<Record<string, string>>({});
  useSelectedItems("report", [...chosen].map((id) => ({ id, name: names[id] ?? id })));
  useEffect(() => {
    const handle = window.setTimeout(() => setQuery(search.trim()), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(handle);
  }, [search]);
  const list = useQuery({
    queryKey: ["artifacts", archived, query],
    queryFn: () => api.artifacts({ archived, q: query || undefined }),
    staleTime: 10_000,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const { dispatch } = useSession();
  const bulk = useMutation({
    mutationFn: async (action: "delete" | "archive" | "restore") => api.artifactsBulk(action, [...chosen]),
    onSuccess: () => {
      setChosen(new Set());
      void queryClient.invalidateQueries({ queryKey: ["artifacts"] });
    },
  });
  const toggle = (id: string) =>
    setChosen((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const items = list.data?.artifacts ?? [];
  const wiki = archived ? undefined : list.data?.wiki;
  const groups = new Map<string, { details: ReturnType<typeof artifactFolder>; members: ArtifactSummary[] }>();
  for (const item of items) {
    const details = artifactFolder(item);
    const group = groups.get(details.key) ?? { details, members: [] };
    group.members.push(item);
    groups.set(details.key, group);
  }
  return (
    <div className="artifacts__dir">
      <ArtifactSettingsBar />
      <div className="artifacts__dir-head">
        <span className="artifacts__views">
          <Button className={`chip${archived ? "" : " chip--active"}`} variant="plain" onClick={() => setArchived(false)}>
            Live
          </Button>
          <Button className={`chip${archived ? " chip--active" : ""}`} variant="plain" onClick={() => setArchived(true)}>
            Archived
          </Button>
        </span>
        <Button
          size="small"
          onClick={() => { dispatch({ type: "open-browser", source: ARTIFACTS_SOURCE, path: "" }); navigate("/"); }}
          title="Browse every artifact's files in the taxonomy view"
        >
          Browse all
        </Button>
      </div>
      <Field label="Search artifacts" hideLabel hint={SEARCH_HINT}>
        <TextInput
          type="search"
          value={search}
          maxLength={200}
          placeholder="Search title, files, kind, channel, owner, summary, wiki"
          onChange={(event) => setSearch(event.target.value)}
        />
      </Field>
      {chosen.size ? (
        <div className="artifacts__bulk">
          <span className="small">{chosen.size} selected</span>
          {archived ? (
            <Button data-permission="artifacts.manage" size="small" onClick={() => bulk.mutate("restore")}>
              Restore
            </Button>
          ) : (
            <Button data-permission="artifacts.manage" size="small" onClick={() => bulk.mutate("archive")}>
              Archive
            </Button>
          )}
          <Button data-permission="artifacts.manage"
            variant="danger" size="small"
            onClick={() => {
              if (window.confirm(`Remove ${chosen.size} artifact(s) from active knowledge? Published versions remain in history.`)) bulk.mutate("delete");
            }}
          >
            Delete
          </Button>
          <Button size="small" onClick={() => setChosen(new Set())}>
            Clear
          </Button>
          {bulk.isError ? <span className="error small">{(bulk.error as Error).message}</span> : null}
          {bulk.data && "note" in bulk.data ? <span className="muted small">{String(bulk.data.note)}</span> : null}
        </div>
      ) : null}
      {list.isLoading ? <div className="artifacts__empty"><span className="spinner" /></div> : null}
      {list.isError ? <p className="error small artifacts__empty">{serviceErrorMessage(list.error)}</p> : null}
      {wiki ? <WikiGroup key={query} wiki={wiki} searching={Boolean(query)} /> : null}
      {!list.isLoading && !list.isError && items.length === 0 ? (
        <div className="artifacts__empty muted small">
          {query ? (
            <p>No {archived ? "archived " : wiki ? "saved " : ""}artifacts match “{query}”.</p>
          ) : archived ? (
            <p>Nothing archived.</p>
          ) : (
            <>
              <p>No artifacts yet.</p>
              <p>
                Save an answer with <strong>Save</strong>, a whole conversation with <strong>Save thread</strong>, or
                turn on auto-save above to keep every <code>@compose</code> answer.
              </p>
            </>
          )}
        </div>
      ) : null}
      {[...groups.entries()].map(([key, { details, members }]) => {
        return (
          <section key={key} className="artifacts__group">
            <Button
              className="artifacts__group-head" variant="plain"
              disabled={!details.browsable}
              onClick={() => { dispatch({ type: "open-browser", source: details.source, path: details.path }); navigate("/"); }}
              title="Open this folder in the taxonomy view"
            >
              <span>{details.label}</span>
              {details.owner ? <span className="muted small">{details.owner === "shared" ? "Shared" : details.owner}</span> : null}
            </Button>
            <ul className="artifacts__list">
              {members.map((item) => (
                <li key={item.id} className="artifacts__row" {...itemMark("report", item.id)}>
                  <Checkbox
                    aria-label={`Select ${item.title}`}
                    checked={chosen.has(item.id)}
                    disabled={item.bulk_supported === false}
                    title={item.bulk_supported === false ? "Manage this artifact individually" : undefined}
                    onChange={() => { setNames((held) => ({ ...held, [item.id]: item.title })); toggle(item.id); }}
                  />
                  <Button className="artifacts__item" variant="plain" data-telemetry-action="artifact.select" onClick={() => onSelect(item.id)}>
                    <span className="artifacts__item-title">{item.title}</span>
                    <span className="muted small">
                      {describe(item)}
                      {item.validity?.state === "changed" ? (
                        <span className="artifacts__badge" title={item.validity.note}> · partly no longer provable</span>
                      ) : null}
                      {item.index_status === "pending" ? (
                        <span className="artifacts__badge" title="Searchable once the scheduled artifacts sync runs">
                          {" "}· not indexed yet
                        </span>
                      ) : null}
                    </span>
                  </Button>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

export function describe(item: ArtifactSummary): string {
  const kind = item.kind === "files" ? "Composed files" : item.kind === "thread" ? "Conversation" : item.kind === "draft" ? "Draft" : "Report";
  const files = item.files.length ? ` · ${item.files.length} file${item.files.length === 1 ? "" : "s"}` : "";
  const channel = item.channel ? ` · ${item.channel}` : "";
  const when = new Date(item.created_at);
  const date = Number.isNaN(when.getTime())
    ? ""
    : ` · ${when.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}`;
  return `${kind}${files}${channel}${date}`;
}

function useTheme(): "light" | "dark" {
  const read = (): "light" | "dark" => {
    const set = document.documentElement.dataset.theme;
    if (set === "dark" || set === "light") return set;
    return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  };
  const [theme, setTheme] = useState(read);
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(read()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return theme;
}

function ArtifactViewer({ id, onBack }: { id: string; onBack: () => void }) {
  const navigate = useNavigate();
  const frameRef = useRef<HTMLIFrameElement>(null);
  const exportRef = useRef<HTMLDetailsElement>(null);
  const queryClient = useQueryClient();
  const { dispatch } = useSession();
  const theme = useTheme();
  const [file, setFile] = useState<string | null>(null);
  const [mode, setMode] = useState<"preview" | "code">("preview");
  const [copied, setCopied] = useState(false);
  const artifact = useQuery({ queryKey: ["artifact", id], queryFn: () => api.artifact(id), retry: false });
  const current = file ? artifact.data?.files.find((f) => f.name === file) : undefined;
  const shownMode = current?.binary ? "preview" : current?.previewable ? mode : "code";
  const document_ = useQuery({
    queryKey: ["artifact-document", id, file, shownMode, theme],
    queryFn: () => api.artifactDocument(id, { file, mode: shownMode, theme }),
    enabled: Boolean(artifact.data),
    staleTime: 60_000,
  });
  const recheck = useMutation({
    mutationFn: () => api.artifact(id, true),
    onSuccess: (fresh) => {
      queryClient.setQueryData(["artifact", id], fresh);
      queryClient.invalidateQueries({ queryKey: ["artifact-document", id] });
      queryClient.invalidateQueries({ queryKey: ["artifacts"] });
    },
  });
  const download = useMutation({
    mutationFn: (options: { format?: string; file?: string | null }) =>
      api.downloadArtifact(id, options),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteArtifact(id),
    onSuccess: ({ visibility }) => {
      if (visibility) trackWrite({ label: "Report removal", source: visibility.source_id, token: visibility, removal: true });
      queryClient.invalidateQueries({ queryKey: ["artifacts"] });
      queryClient.invalidateQueries({ queryKey: ["browse"] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
      onBack();
    },
  });
  const watching = useMutation({
    mutationFn: async (on: boolean): Promise<unknown> => (on ? api.watch({ artifact_id: id }) : api.unwatch(id)),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["watches"] }),
  });
  const watched = useQuery({ queryKey: ["watches"], queryFn: () => api.watches(), retry: false });
  const isWatched =
    watching.isSuccess ? watching.variables : Boolean(watched.data?.watches.some((w) => w.artifact_id === id));
  useEffect(() => {
    setFile(null);
    setCopied(false);
  }, [id]);
  useEffect(() => {
    const openEvidence = (event: MessageEvent) => {
      if (event.source !== frameRef.current?.contentWindow) return;
      const message = event.data;
      if (message?.type !== "pheasant-evidence" || typeof message.source !== "string" || typeof message.path !== "string") return;
      dispatch({ type: "open-file", file: { source: message.source, path: message.path } });
      navigate("/");
    };
    window.addEventListener("message", openEvidence);
    return () => window.removeEventListener("message", openEvidence);
  }, [dispatch, navigate]);

  if (artifact.isError) {
    const gone = artifact.error instanceof ApiError && artifact.error.status === 404;
    return (
      <div className="artifacts__empty">
        <p className="muted small">
          {gone ? "This artifact is no longer kept: it was deleted or removed from the index." : (artifact.error as Error).message}
        </p>
        <Button size="small" onClick={onBack}>
          All artifacts
        </Button>
      </div>
    );
  }
  const data = artifact.data;
  if (!data) return <div className="artifacts__empty"><span className="spinner" /></div>;

  const copy = async () => {
    const content = data.payload.files.find((f) => f.name === file)?.content ?? "";
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };
  const error = (download.error ?? remove.error ?? watching.error ?? recheck.error) as Error | null;
  const exportAs = (format: string) => {
    if (exportRef.current) exportRef.current.open = false;
    download.mutate({ format });
  };

  return (
    <div className="artifact">
      <div className="artifact__head">
        <Button variant="ghost" size="small" onClick={onBack} title="All artifacts" aria-label="All artifacts">
          ←
        </Button>
        <div className="artifact__title">
          <strong title={data.title}>{data.title}</strong>
          <span className="muted small">
            {describe(data)}
            {data.owner ? ` · ${data.owner}` : ""}
          </span>
        </div>
        <div className="artifact__head-actions">
          {data.kind === "draft" ? (
            <Button
              size="small"
              variant="primary"
              onClick={() => {
                dispatch({ type: "open-draft", id });
                navigate("/");
              }}
              title="Open it beside the chat, with the support for each sentence"
            >
              Open draft
            </Button>
          ) : null}
          {watched.data?.enabled ? (
            <Button
              size="small"
              onClick={() => watching.mutate(!isWatched)}
              disabled={watching.isPending || Boolean(data.archived_at)}
              title={
                isWatched
                  ? "Stop watching this artifact"
                  : "Be told before this artifact is deleted or archived; a question is also asked again after a sync"
              }
            >
              {isWatched ? "Unwatch" : "Watch"}
            </Button>
          ) : null}
          {data.folder ? (
            <Button
              size="small"
              onClick={() => {
                dispatch({ type: "open-browser", source: data.source ?? ARTIFACTS_SOURCE, path: data.folder ?? "" });
                navigate("/");
              }}
              title={`Its files in the taxonomy view: ${data.source}/${data.folder}`}
            >
              Folder
            </Button>
          ) : null}
        </div>
      </div>
      <div className="artifact__bar">
        <div className="artifact__tabs" role="tablist" aria-label="Files">
          <Button
            role="tab"
            aria-selected={file === null}
            className={`chip${file === null ? " chip--active" : ""}`} variant="plain"
            onClick={() => setFile(null)}
          >
            {data.kind === "report" ? "Report" : data.kind === "draft" ? "Draft" : "Everything"}
          </Button>
          {data.files.map((f) => (
            <Button
              role="tab"
              key={f.name}
              aria-selected={file === f.name}
              className={`chip chip--mono${file === f.name ? " chip--active" : ""}`} variant="plain"
              onClick={() => setFile(f.name)}
            >
              {f.name}
            </Button>
          ))}
        </div>
        <details className="artifact__export" ref={exportRef}>
          <summary className="btn btn--small">Export ▾</summary>
          <div className="artifact__export-menu" role="menu">
            {data.kind === "draft"
              ? EXPORTS.map(({ format, label }) => (
                  <Button key={format} variant="plain" role="menuitem" onClick={() => exportAs(format)}>
                    {label}
                  </Button>
                ))
              : null}
            {data.kind !== "draft" && data.files.length ? (
              <Button variant="plain" role="menuitem" onClick={() => exportAs("zip")} title="Every file, a README and the HTML report">
                Download .zip
              </Button>
            ) : null}
            {data.kind === "draft" ? null : (
              <>
                <Button variant="plain" role="menuitem" onClick={() => exportAs("html")} title="One self-contained page, in pheasant's style">
                  HTML page
                </Button>
                <Button variant="plain" role="menuitem" onClick={() => exportAs("markdown")}>
                  Markdown
                </Button>
              </>
            )}
          </div>
        </details>
        <Button data-permission="artifacts.manage"
          className="artifact__delete" variant="ghost" size="small"
          onClick={() => {
            if (window.confirm(`Remove "${data.title}" from active knowledge and search? Published versions remain in history.`))
              remove.mutate();
          }}
          title="Delete this artifact"
        >
          Delete
        </Button>
      </div>
      {current ? (
        <div className="artifact__actions" aria-label={`${current.name}`}>
          {current.previewable && !current.binary ? (
            <div className="segmented" role="group" aria-label="Show as">
              <Button className={mode === "preview" ? "active" : ""} variant="plain" onClick={() => setMode("preview")}>
                Preview
              </Button>
              <Button className={mode === "code" ? "active" : ""} variant="plain" onClick={() => setMode("code")}>
                Code
              </Button>
            </div>
          ) : null}
          {!current.binary ? (
            <Button size="small" onClick={copy}>
              {copied ? "Copied" : "Copy"}
            </Button>
          ) : null}
          <Button size="small" onClick={() => download.mutate({ file: current.name })}>
            Download
          </Button>
        </div>
      ) : null}
      {data.validity ? (
        <div className="artifact__actions" role="status">
          <span className={data.validity.state === "changed" ? "error small" : "muted small"}>{data.validity.note}</span>
          <Button size="small" pending={recheck.isPending} onClick={() => recheck.mutate()} title="Ask the serving side whether each quoted passage is still the same">
            Check again
          </Button>
        </div>
      ) : null}
      {error ? <p className="error small">{error.message}</p> : null}
      <div className="artifact__frame-wrap">
        {document_.data !== undefined ? (
          <iframe
            ref={frameRef}
            className="artifact__frame"
            title={current ? current.name : data.title}
            sandbox="allow-scripts"
            srcDoc={document_.data}
          />
        ) : document_.isError ? (
          <p className="error small">{(document_.error as Error).message}</p>
        ) : (
          <span className="spinner" />
        )}
      </div>
    </div>
  );
}

export const SHOW_ARTIFACTS_EVENT = "pheasant:show-artifacts";

export function showArtifacts(): void {
  window.dispatchEvent(new Event(SHOW_ARTIFACTS_EVENT));
}

export function ArtifactCard({ artifact, onOpen }: { artifact: ArtifactSummary; onOpen: () => void }) {
  const download = useMutation({ mutationFn: () => api.downloadArtifact(artifact.id, { format: "zip" }) });
  return (
    <div className="artifact-card">
      <Button
        className="artifact-card__open" variant="plain"
        onClick={() => {
          onOpen();
          showArtifacts();
        }}
        title="Open in the Artifacts tab"
      >
        <span className="artifact-card__icon" aria-hidden>
          {artifact.kind === "files" ? "{ }" : "≡"}
        </span>
        <span className="artifact-card__text">
          <strong>{artifact.title}</strong>
          <span className="muted small">
            {artifact.files.length ? artifact.files.map((f) => f.name).join(" · ") : describe(artifact)}
          </span>
        </span>
      </Button>
      {artifact.files.length ? (
        <Button size="small" onClick={() => download.mutate()} disabled={download.isPending}>
          {download.isPending ? "…" : "Download .zip"}
        </Button>
      ) : null}
    </div>
  );
}
