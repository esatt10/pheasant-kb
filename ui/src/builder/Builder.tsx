import { useEffect, useMemo, useRef, useState } from "react";
import { useOpenItem } from "../agent/OpenItem";
import { ExportPackDialog } from "../packs/ExportPackDialog";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { onApiAuthChanged, setActiveKnowledgeBase } from "../api/client";
import { knowledgeBases, type KnowledgeBaseEntry } from "../api/knowledgeBases";
import { FileViewer } from "../browser/FileViewer";
import { ViewerKnowledgeBase } from "../browser/viewerScope";
import { Button, Select, TextInput } from "../components/form";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { Canvas, type ModelCard, type Selection, type SourceCard } from "./Canvas";
import { Explorer, Tick } from "./Explorer";
import { fromExpression, loadDocuments, loadDraft, loadModels, removeModel, resolveModel, saveDraft, saveModel, type Draft, type SavedModel } from "./data";
import {
  NEW_MODEL,
  WHOLE,
  countIncluded,
  describePicks,
  fromDocuments,
  isWhole,
  limitProblem,
  modelId,
  nameProblem,
  sameLinks,
  setPick,
  withPicks,
  type Doc,
  type Links,
  type Picks,
  type Point,
} from "./model";
import "./builder.css";

interface Model {
  id: string;
  revision: number;
  saved: Links | null;
  links: Links | null;
  groups?: unknown;
}

type Catalog = { docs: Doc[] | null; error: string | null };

const message = (reason: unknown) => (reason instanceof Error ? reason.message : "That did not work.");
const filesText = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;
const edits = new Map<string, Links>();

function toModel(saved: SavedModel): Model {
  const links = fromExpression(saved.expression);
  return { id: saved.id, revision: saved.revision, saved: links, links: edits.get(`${saved.id}@${saved.revision}`) ?? links, groups: saved.expression.groups };
}

export function Builder() {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const reset = () => {
      edits.clear();
      setVersion((n) => n + 1);
    };
    const off = onApiAuthChanged(reset);
    window.addEventListener("pheasant:local-auth-changed", reset);
    return () => {
      off();
      window.removeEventListener("pheasant:local-auth-changed", reset);
    };
  }, []);
  return <Session key={version} />;
}

function Session() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const phone = useMediaQuery("(max-width: 860px)");
  const [bases, setBases] = useState<KnowledgeBaseEntry[] | null>(null);
  const [models, setModels] = useState<Model[]>([]);
  const [shared, setShared] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [catalogs, setCatalogs] = useState<Record<string, Catalog>>({});
  const [selection, setSelection] = useState<Selection>(null);
  useOpenItem("knowledge_base", selection?.kind === "kb" ? selection.id : null);
  const [target, setTarget] = useState(NEW_MODEL);
  const [file, setFile] = useState<{ kb: string; doc: Doc } | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [stuck, setStuck] = useState("");
  const [sheet, setSheet] = useState(false);
  const [sharing, setSharing] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void Promise.all([knowledgeBases.list(), loadModels(), loadDraft()])
      .then(([listed, built, held]) => {
        if (!live) return;
        const native = listed.knowledge_bases.filter(
          (kb) => kb.kind !== "composed" && kb.kind !== "task" && kb.composition_mode !== "reference" && (kb.lifecycle === "active" || kb.kind === "configured"),
        );
        setBases(native);
        setModels(built.models.map(toModel));
        setShared(built.shared);
        last.current = JSON.stringify([held.positions, held.name, held.links]);
        revision.current = held.revision;
        setDraft(held);
        follow(native, built.models, held);
      })
      .catch((reason) => live && setError(message(reason)));
    return () => {
      live = false;
    };
  }, []);

  function follow(native: KnowledgeBaseEntry[], built: SavedModel[], held: Draft) {
    const kb = params.get("kb");
    const source = params.get("source");
    const folder = params.get("folder");
    const union = (params.get("union") ?? "").split(",").map((id) => id.trim()).filter(Boolean);
    if (union.length) {
      const known = union.filter((id) => native.some((entry) => entry.id === id));
      let links = held.links;
      for (const id of known) links = withPicks(links, id, WHOLE);
      setDraft({ ...held, links });
      if (known.length < union.length) setError(known.length ? "Some of those knowledge bases can't be opened here, so they were left out." : "None of those knowledge bases can be opened here.");
      setSelection({ kind: "model", id: NEW_MODEL });
      setParams({ new: "1" }, { replace: true });
    } else if (kb && source && folder && native.some((entry) => entry.id === kb)) {
      setDraft({ ...held, links: withPicks(held.links, kb, setPick(held.links[kb] ?? {}, { level: "folder", source, path: folder }, true)) });
      setSelection({ kind: "kb", id: kb });
      setParams({ new: "1" }, { replace: true });
    } else {
      const built_ = params.get("built") ?? (kb && built.some((model) => model.id === kb) ? kb : null);
      if (built_ && built.some((model) => model.id === built_)) choose({ kind: "model", id: built_ });
      else if (params.has("new")) setSelection({ kind: "model", id: NEW_MODEL });
      else if (kb) setSelection({ kind: "kb", id: kb });
    }
  }

  const requested = params.get("built") ?? params.get("kb");
  const place: Selection = params.has("new")
    ? { kind: "model", id: NEW_MODEL }
    : requested && models.some((model) => model.id === requested)
      ? { kind: "model", id: requested }
      : requested && bases?.some((kb) => kb.id === requested)
        ? { kind: "kb", id: requested }
        : null;

  function choose(next: Selection) {
    setSelection(next);
    setError("");
    setNotice("");
    if (next?.kind === "model") setTarget(next.id);
    if (!next || next.kind === "model" || next.id !== file?.kb) setFile(null);
  }
  function open(next: Selection) {
    choose(next);
    setParams(!next ? {} : next.id === NEW_MODEL ? { new: "1" } : next.kind === "model" ? { built: next.id } : { kb: next.id });
  }

  const revision = useRef(0);
  const saving = useRef<Promise<void>>(Promise.resolve());
  const last = useRef("");
  const stored = draft ? JSON.stringify([draft.positions, draft.name, draft.links]) : "";
  useEffect(() => {
    if (!draft || last.current === stored || stuck) return;
    const write = () => {
      if (last.current === stored) return;
      last.current = stored;
      saving.current = saving.current.then(async () => {
        try {
          revision.current = await saveDraft(draft, revision.current);
        } catch (reason) {
          setStuck(message(reason));
        }
      });
    };
    const timer = window.setTimeout(write, 500);
    window.addEventListener("pagehide", write);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("pagehide", write);
      pending.current = write;
    };
  }, [stored, stuck]);
  const pending = useRef<(() => void) | null>(null);
  useEffect(() => () => pending.current?.(), []);

  const changed = models.filter((model) => model.links && model.saved && !sameLinks(model.links, model.saved));
  const unsaved = changed.length > 0;
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);

  const loading = useRef(new Set<string>());
  function need(kb: string) {
    if (loading.current.has(kb) || !bases?.some((entry) => entry.id === kb)) return;
    loading.current.add(kb);
    setCatalogs((held) => ({ ...held, [kb]: { docs: null, error: null } }));
    loadDocuments(kb).then(
      (docs) => setCatalogs((held) => ({ ...held, [kb]: { docs, error: null } })),
      (reason) => {
        loading.current.delete(kb);
        setCatalogs((held) => ({ ...held, [kb]: { docs: null, error: message(reason) } }));
      },
    );
  }

  const linksOf = (id: string): Links | null => (id === NEW_MODEL ? (draft?.links ?? {}) : (models.find((model) => model.id === id)?.links ?? null));
  function setLinks(id: string, next: Links) {
    const problem = limitProblem(next);
    if (problem) {
      setError(problem);
      return;
    }
    setError("");
    setNotice("");
    if (id === NEW_MODEL) setDraft((held) => held && { ...held, links: next });
    else
      setModels((held) =>
        held.map((model) => {
          if (model.id !== id) return model;
          edits.set(`${id}@${model.revision}`, next);
          return { ...model, links: next };
        }),
      );
  }
  function link(kb: string, id: string) {
    const links = linksOf(id);
    if (!links) {
      setError(`${id} was built from selections this view can't draw. Open it to turn them into a file list first.`);
      return;
    }
    if (!links[kb]) setLinks(id, withPicks(links, kb, WHOLE));
    choose({ kind: "model", id });
  }
  const unlink = (kb: string, id: string) => {
    const links = linksOf(id);
    if (links) setLinks(id, withPicks(links, kb, {}));
  };
  function explore(kb: string, id: string) {
    choose({ kind: "kb", id: kb });
    setTarget(id);
  }

  const baseName = (kb: string) => bases?.find((entry) => entry.id === kb)?.name ?? kb;
  const cards: { id: string; links: Links | null; saved: Links | null }[] = [...models, { id: NEW_MODEL, links: draft?.links ?? {}, saved: {} }];
  const visible = cards.filter((model) => {
    if (!place) return true;
    if (place.kind === "model") return model.id === place.id;
    return model.id === NEW_MODEL || Boolean(model.links?.[place.id]);
  });
  const linked = new Set(visible.flatMap((model) => Object.keys(model.links ?? {})));
  const everyBase = !place || place.id === NEW_MODEL;
  const sources: SourceCard[] = useMemo(() => {
    const listed = (bases ?? []).filter((kb) => everyBase || linked.has(kb.id) || (place?.kind === "kb" && place.id === kb.id));
    const missing = [...linked].filter((kb) => bases && !bases.some((entry) => entry.id === kb));
    return [
      ...listed.map((kb) => ({ id: kb.id, name: kb.name, files: catalogs[kb.id]?.docs?.length ?? kb.documents })),
      ...missing.map((kb) => ({ id: kb, name: kb, files: null, missing: true })),
    ];
  }, [bases, catalogs, [...linked].join(), everyBase, place?.id]);

  function count(kb: string, picks: Picks): number | null {
    const docs = catalogs[kb]?.docs;
    if (docs) return countIncluded(picks, docs);
    const base = bases?.find((entry) => entry.id === kb);
    if (!base) return 0;
    return isWhole(picks) ? base.documents : null;
  }
  const modelCards: ModelCard[] = visible.map((model) => ({
    id: model.id,
    name: model.id === NEW_MODEL ? draft?.name.trim() || "Untitled" : model.id,
    links: model.links,
    counts: Object.fromEntries(Object.entries(model.links ?? {}).map(([kb, picks]) => [kb, count(kb, picks)])),
    dirty: Boolean(model.links && model.saved && !sameLinks(model.links, model.saved)),
  }));
  const partial = visible.flatMap((model) => Object.entries(model.links ?? {}).filter(([, picks]) => !isWhole(picks)).map(([kb]) => kb));
  const wanted = [...new Set([...partial, ...(selection?.kind === "kb" ? [selection.id] : [])])].join("\n");
  useEffect(() => {
    if (bases) for (const kb of wanted.split("\n").filter(Boolean)) need(kb);
  }, [wanted, bases]);

  async function run(label: string, work: () => Promise<void>) {
    if (busy) return;
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await work();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy("");
    }
  }
  const taken = [...(bases ?? []).map((kb) => kb.id), ...models.map((model) => model.id)];
  const refresh = () => void queryClient.invalidateQueries();

  const save = (id: string) =>
    run("Saving…", async () => {
      const links = linksOf(id);
      if (!links || !draft) return;
      if (id !== NEW_MODEL) {
        const model = models.find((entry) => entry.id === id)!;
        const saved = await saveModel(id, model.revision, links, model.groups);
        edits.delete(`${id}@${model.revision}`);
        setModels((held) => held.map((entry) => (entry.id === id ? { ...entry, revision: saved.revision, saved: links, links } : entry)));
        setNotice(`Saved. ${id} now holds ${filesText(saved.files)}.`);
        refresh();
        return;
      }
      const problem = nameProblem(draft.name, taken);
      if (problem) throw new Error(problem);
      const made = modelId(draft.name);
      const saved = await saveModel(made, 0, links);
      const { [`model:${NEW_MODEL}`]: spot, ...rest } = draft.positions;
      setModels((held) => [...held, { id: made, revision: saved.revision, saved: links, links }].sort((a, b) => a.id.localeCompare(b.id)));
      setDraft({ ...draft, name: "", links: {}, positions: spot ? { ...rest, [`model:${made}`]: spot } : rest });
      setTarget(made);
      setSelection({ kind: "model", id: made });
      setFile(null);
      if (params.has("new")) setParams({ built: made }, { replace: true });
      setNotice(`Built ${made} with ${filesText(saved.files)}.`);
      refresh();
    });
  const discard = (id: string) => {
    if (id === NEW_MODEL) {
      setDraft((held) => held && { ...held, name: "", links: {} });
      return;
    }
    setModels((held) =>
      held.map((model) => {
        if (model.id !== id) return model;
        edits.delete(`${id}@${model.revision}`);
        return { ...model, links: model.saved };
      }),
    );
  };
  const remove = (id: string) => {
    if (!window.confirm(`Delete ${id}? The files it draws on stay where they are. Anything you saved or uploaded in ${id} is deleted with it.`)) return;
    void run("Deleting…", async () => {
      const model = models.find((entry) => entry.id === id)!;
      await removeModel(id, model.revision);
      edits.delete(`${id}@${model.revision}`);
      setModels((held) => held.filter((entry) => entry.id !== id));
      setTarget(NEW_MODEL);
      setSelection(null);
      setParams({}, { replace: true });
      setNotice(`Deleted ${id}.`);
      refresh();
    });
  };
  const convert = (id: string) =>
    run("Reading its files…", async () => {
      const links = fromDocuments(await resolveModel(id));
      setLinks(id, links);
      setModels((held) => held.map((model) => (model.id === id ? { ...model, saved: {} } : model)));
    });
  const ask = (id: string) => {
    setActiveKnowledgeBase(id);
    navigate("/");
  };

  if (!bases || !draft) {
    return (
      <div className="kb-builder">
        {error ? <p className="error kb-builder__loading" role="alert">{error}</p> : <p className="muted kb-builder__loading" role="status"><span className="spinner" /> Loading your knowledge bases…</p>}
      </div>
    );
  }

  const targetLinks = linksOf(target);
  const targetName = target === NEW_MODEL ? draft.name.trim() || "New knowledge base" : target;
  const dirty = (id: string) => (id === NEW_MODEL ? Object.keys(draft.links).length > 0 || Boolean(draft.name) : changed.some((model) => model.id === id));
  const targetPicker = (label: string) => (
    <Select value={target} aria-label={label} onChange={(event) => { setTarget(event.target.value); if (phone) setSelection((held) => (held?.kind === "model" ? { kind: "model", id: event.target.value } : held)); }}>
      <option value={NEW_MODEL}>{draft.name.trim() ? `${draft.name.trim()} (new)` : "New knowledge base"}</option>
      {models.map((model) => <option key={model.id} value={model.id}>{model.id}{changed.includes(model) ? " (unsaved)" : ""}</option>)}
    </Select>
  );
  const explorer = (kb: string) => (
    <Explorer
      key={kb}
      kb={kb}
      name={baseName(kb)}
      docs={catalogs[kb]?.docs ?? null}
      error={catalogs[kb]?.error ?? null}
      picks={targetLinks?.[kb] ?? {}}
      editable={Boolean(targetLinks) && !busy}
      drill={phone}
      openPath={file?.kb === kb ? file.doc : null}
      onPicks={(next) => targetLinks && setLinks(target, withPicks(targetLinks, kb, next))}
      onOpenFile={(doc) => setFile({ kb, doc })}
    />
  );
  const viewer = file ? (
    <ViewerKnowledgeBase.Provider value={file.kb}>
      <FileViewer
        source={file.doc.source}
        path={file.doc.path}
        onClose={() => setFile(null)}
        onOpenPath={(path) => {
          const doc = catalogs[file.kb]?.docs?.find((entry) => entry.source === file.doc.source && entry.path === path);
          if (doc) setFile({ kb: file.kb, doc });
        }}
        onBrowse={() => undefined}
        onAsk={() => undefined}
        onShowInGraph={() => undefined}
      />
    </ViewerKnowledgeBase.Provider>
  ) : null;

  const details = (id: string) => {
    const fresh = id === NEW_MODEL;
    const links = linksOf(id);
    const kbs = Object.keys(links ?? {}).sort();
    const others = bases.filter((kb) => !links?.[kb.id]);
    const problem = fresh && draft.name.trim() ? nameProblem(draft.name, taken) : null;
    return (
      <div className="kb-details">
        {fresh ? (
          <label className="kb-details__name">
            Name
            <TextInput value={draft.name} maxLength={80} placeholder="Launch plan" onChange={(event) => { const name = event.target.value; setError(""); setDraft((held) => held && { ...held, name }); }} />
            {problem ? <small className="error">{problem}</small> : draft.name.trim() && modelId(draft.name) !== draft.name.trim() ? <small className="muted">Saved as {modelId(draft.name)}</small> : null}
          </label>
        ) : null}
        {links === null ? (
          <div className="kb-details__locked">
            <p>This one was built from selections this view can't draw, such as topics or another built knowledge base. It still works as it is.</p>
            <Button size="small" pending={Boolean(busy)} onClick={() => void convert(id)}>Turn into a file list to edit</Button>
            <p className="muted small">New files won't join a file list by themselves.</p>
          </div>
        ) : (
          <>
            <h3>Built from</h3>
            {kbs.length ? (
              <ul className="kb-details__inputs">
                {kbs.map((kb) => (
                  <li key={kb}>
                    <Button variant="plain" className="kb-details__input" onClick={() => { setSheet(false); explore(kb, id); }}>
                      <strong>{baseName(kb)}</strong>
                      <small>{bases.some((entry) => entry.id === kb) ? describePicks(links[kb]) : "not available to you; disconnect it to save"}</small>
                    </Button>
                    <Button variant="icon" size="small" aria-label={`Disconnect ${baseName(kb)}`} disabled={Boolean(busy)} onClick={() => unlink(kb, id)}>×</Button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted small">{phone ? "Nothing yet. Tick knowledge bases, folders or files." : "Nothing yet. Drag a line from a knowledge base, or add one here."}</p>
            )}
            {others.length ? (
              <Select value="" aria-label="Add a knowledge base" disabled={Boolean(busy)} onChange={(event) => event.target.value && setLinks(id, withPicks(links, event.target.value, WHOLE))}>
                <option value="">Add a knowledge base…</option>
                {others.map((kb) => <option key={kb.id} value={kb.id}>{kb.name}</option>)}
              </Select>
            ) : null}
            <p className="muted small">Whole knowledge bases, sources and folders stay live: new files join by themselves. Files you tick one by one stay as picked.</p>
          </>
        )}
        <div className="kb-details__actions">
          {links ? (
            <Button variant="primary" pending={busy === "Saving…"} disabled={Boolean(busy) || !kbs.length || (fresh ? !draft.name.trim() || Boolean(problem) : !dirty(id))} onClick={() => void save(id)}>
              {fresh ? "Build knowledge base" : "Save changes"}
            </Button>
          ) : null}
          {links && dirty(id) ? <Button disabled={Boolean(busy)} onClick={() => discard(id)}>{fresh ? "Clear" : "Undo changes"}</Button> : null}
          {fresh ? null : <Button disabled={Boolean(busy)} onClick={() => ask(id)}>Ask it</Button>}
          {fresh ? null : <Button disabled={Boolean(busy) || dirty(id)} title={dirty(id) ? "Save your changes first" : undefined} onClick={() => setSharing(id)}>Share</Button>}
          {fresh ? null : <Button variant="danger" disabled={Boolean(busy)} onClick={() => remove(id)}>Delete</Button>}
        </div>
        {shared && fresh ? <p className="muted small">You are using a shared token, so anyone with it can open and change what you build.</p> : null}
      </div>
    );
  };
  const messages = (
    <>
      {error ? <p className="kb-builder__message kb-builder__message--error" role="alert">{error}</p> : null}
      {notice ? <p className="kb-builder__message" role="status">{notice}</p> : null}
      {stuck ? (
        <p className="kb-builder__message kb-builder__message--error" role="alert">
          The canvas stopped saving: {stuck} <Button size="small" onClick={() => window.location.reload()}>Reload</Button>
        </p>
      ) : null}
      {sharing ? <ExportPackDialog knowledgeBase={sharing} name={baseName(sharing)} onClose={() => setSharing(null)} /> : null}
    </>
  );

  if (phone) {
    const links = targetLinks ?? {};
    const totals = Object.entries(links).map(([kb, picks]) => count(kb, picks));
    const total = totals.some((n) => n === null) ? null : totals.reduce<number>((n, more) => n + (more ?? 0), 0);
    const inside = selection?.kind === "kb" ? selection.id : null;
    return (
      <div className="kb-builder kb-builder--phone">
        <header className="kb-phone__head">{targetPicker("Knowledge base to edit")}</header>
        {messages}
        {viewer ? (
          <div className="kb-phone__viewer">{viewer}</div>
        ) : inside ? (
          <>
            <Button variant="plain" className="kb-phone__back" onClick={() => setSelection(null)}>‹ All knowledge bases</Button>
            <h2 className="kb-phone__title">{baseName(inside)}</h2>
            {explorer(inside)}
          </>
        ) : (
          <ul className="kb-phone__bases" aria-label="Knowledge bases">
            {bases.map((kb) => (
              <li className="kb-row" key={kb.id}>
                <Tick label={`Include ${kb.name}`} checked={Boolean(links[kb.id] && isWhole(links[kb.id]))} mixed={Boolean(links[kb.id] && !isWhole(links[kb.id]))} disabled={!targetLinks || Boolean(busy)} onChange={(on) => targetLinks && setLinks(target, withPicks(targetLinks, kb.id, on ? WHOLE : {}))} />
                <Button variant="plain" className="kb-row__name" onClick={() => setSelection({ kind: "kb", id: kb.id })}>
                  <span className="kb-row__label">{kb.name}</span>
                  <small>{links[kb.id] ? describePicks(links[kb.id]) : filesText(kb.documents)}  ›</small>
                </Button>
              </li>
            ))}
          </ul>
        )}
        {sheet ? <section className="kb-phone__sheet" aria-label={targetName}><h2>{targetName}</h2>{details(target)}</section> : null}
        <footer className="kb-phone__bar">
          <span>{targetLinks ? `${total === null ? "Counting…" : filesText(total)} from ${Object.keys(links).length} KB${Object.keys(links).length === 1 ? "" : "s"}` : "Not editable here"}</span>
          <Button size="small" aria-expanded={sheet} onClick={() => setSheet(!sheet)}>{sheet ? "Back to files" : "Review and save"}</Button>
        </footer>
      </div>
    );
  }

  const title = !place ? "Workspace" : place.id === NEW_MODEL ? "New knowledge base" : place.kind === "kb" ? baseName(place.id) : place.id;
  return (
    <div className="kb-builder">
      <header className="kb-builder__bar">
        <nav className="kb-builder__crumbs" aria-label="Builder view">
          {place ? <><Button variant="plain" onClick={() => open(null)}>Workspace</Button><span aria-hidden="true">›</span></> : null}
          <h1 aria-current="page">{title}</h1>
        </nav>
        <Select
          aria-label="Open a view"
          value={!place ? "" : `${place.kind}:${place.id}`}
          onChange={(event) => {
            const [kind, ...rest] = event.target.value.split(":");
            open(kind ? { kind: kind as "kb" | "model", id: rest.join(":") } : null);
          }}
        >
          <option value="">Workspace: everything</option>
          {models.length ? <optgroup label="Built">{models.map((model) => <option key={model.id} value={`model:${model.id}`}>{model.id}</option>)}</optgroup> : null}
          <optgroup label="Knowledge bases">{bases.map((kb) => <option key={kb.id} value={`kb:${kb.id}`}>{kb.name}</option>)}</optgroup>
          <option value={`model:${NEW_MODEL}`}>New knowledge base</option>
        </Select>
        <Button variant="primary" onClick={() => open({ kind: "model", id: NEW_MODEL })}>New knowledge base</Button>
        {busy ? <span className="muted small" role="status">{busy}</span> : null}
        {unsaved ? <span className="pill pill--warn">{changed.length} unsaved</span> : null}
      </header>
      {messages}
      <div className="kb-builder__body">
        {selection ? (
          <aside className="kb-pane" aria-label={selection.kind === "kb" ? `Files in ${baseName(selection.id)}` : "Details"}>
            <header className="kb-pane__head">
              <h2>{selection.kind === "kb" ? baseName(selection.id) : selection.id === NEW_MODEL ? draft.name.trim() || "New knowledge base" : selection.id}</h2>
              {place?.kind === selection.kind && place.id === selection.id ? null : <Button size="small" onClick={() => open(selection)}>Open view</Button>}
              <Button variant="icon" size="small" aria-label="Close panel" onClick={() => choose(null)}>×</Button>
            </header>
            {selection.kind === "kb" ? (
              <>
                <label className="kb-pane__target">Choosing for {targetPicker("Choosing files for")}</label>
                {targetLinks ? null : <p className="muted kb-explorer__note">{target} was built from selections this view can't draw. Open it to turn them into a file list.</p>}
                {bases.some((kb) => kb.id === selection.id) ? explorer(selection.id) : <p className="muted kb-explorer__note">This knowledge base is no longer available to you.</p>}
              </>
            ) : (
              details(selection.id)
            )}
          </aside>
        ) : null}
        <div className="kb-stage">
        {viewer ? <section className="kb-viewer" aria-label="File">{viewer}</section> : null}
        <Canvas
          key={place ? `${place.kind}:${place.id}` : "all"}
          sources={sources}
          models={modelCards}
          positions={draft.positions}
          selection={selection}
          target={target}
          onMove={(key: string, at: Point) => setDraft((held) => held && { ...held, positions: { ...held.positions, [key]: at } })}
          onArrange={() => setDraft((held) => held && { ...held, positions: {} })}
          onSelect={choose}
          onOpen={open}
          onLink={link}
          onUnlink={unlink}
          onExplore={explore}
        />
        </div>
      </div>
    </div>
  );
}
