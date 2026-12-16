import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { onApiAuthChanged, onApiAuthRequired, request } from "../api/client";
import { knowledgeBases, type KnowledgeBaseEntry } from "../api/knowledgeBases";
import { addTaxonomy, loadCatalog, previewFile, type CatalogFile } from "../api/builderCatalog";
import { catalogTree, identity, selectionExpression, type Branch, type Member } from "./builderTree";
import "./knowledgeBuilder.css";

type Focus = { id: string; name: string; description?: string; kb: string; kind: string; files: Member[]; file?: Member };
type Scope = { id: string; revision: number };
type DocumentSet = { documents: Record<string, Member[]> };
type Review = { plan_id: string; token: string; body: Record<string, unknown>; files: Member[] };
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const post = <T,>(path: string, body: unknown) => request<T>(path, { ...unbound, method: "POST", body: JSON.stringify(body) });
const plural = (n: number) => n.toLocaleString() + (n === 1 ? " file" : " files");
const message = (e: unknown) => e instanceof Error ? e.message : "Unable to load this selection.";
const order = (a: Branch, b: Branch) => Number(!!a.file) - Number(!!b.file) || a.label.localeCompare(b.label, undefined, { numeric: true });

function Glyph({ kind }: { kind: string }) {
  return <svg className="builder-glyph" aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round">
    {kind === "file" ? <path d="M6 3h8l5 5v13H6z M14 3v6h5 M9 13h7 M9 17h5" /> :
      kind === "kb" ? <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v14a8 3 0 0 0 16 0V5 M4 12a8 3 0 0 0 16 0" /></> :
      kind === "topic" ? <><path d="M12 7v5M6 17v-5h12v5"/><circle cx="12" cy="5" r="2.5"/><circle cx="6" cy="19" r="2.5"/><circle cx="18" cy="19" r="2.5"/></> :
      <path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10H3z M3 10h18"/>}
  </svg>;
}

export function KnowledgeBuilder() {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const reset = () => setVersion(v => v + 1);
    const off = onApiAuthChanged(reset);
    window.addEventListener("pheasant:local-auth-changed", reset);
    return () => { off(); window.removeEventListener("pheasant:local-auth-changed", reset); };
  }, []);
  return <BuilderSession key={version} />;
}

function BuilderSession() {
  const [bases, setBases] = useState<KnowledgeBaseEntry[]>([]);
  const [scopes, setScopes] = useState<Scope[]>([]);
  const [catalogs, setCatalogs] = useState<Record<string, CatalogFile[]>>({});
  const [loading, setLoading] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [pages, setPages] = useState<Record<string, number>>({});
  const [mode, setMode] = useState<"Folders" | "Taxonomy">("Folders");
  const [filter, setFilter] = useState("");
  const [focus, setFocus] = useState<Focus | null>(null);
  const [preview, setPreview] = useState("");
  const [chosen, setChosen] = useState<Map<string, Member>>(new Map());
  const [name, setName] = useState("");
  const [review, setReview] = useState<Review | null>(null);
  const [saved, setSaved] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<{path?: string; origin?: string; snippet?: string; text?: string}[] | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [access, setAccess] = useState("Checking workspace access…");
  const [locked, setLocked] = useState(false);
  const [initial, setInitial] = useState(true);
  const [showFiles, setShowFiles] = useState(false);
  const [drag, setDrag] = useState<{x:number;y:number;toX:number;toY:number;node:Focus} | null>(null);
  const [lines, setLines] = useState<string[]>([]);
  const board = useRef<HTMLDivElement>(null);
  const destination = useRef<HTMLDivElement>(null);
  const catalog = useRef<HTMLDivElement>(null);
  const previewEpoch = useRef(0);
  const focused = useRef("");
  const files = useMemo(() => Array.from(chosen.values()), [chosen]);
  const trees = useMemo(() => new Map(Object.entries(catalogs).map(([kb, docs]) =>
    [kb, catalogTree(kb, docs, mode === "Taxonomy")])), [catalogs, mode]);
  const fetchingTopics = useRef(new Set<string>());
  useEffect(() => {
    if (mode !== "Taxonomy") return;
    for (const [kb, docs] of Object.entries(catalogs)) {
      if (!open.has("kb:" + kb) || !docs.length || docs[0].taxonomy || fetchingTopics.current.has(kb)) continue;
      fetchingTopics.current.add(kb);
      void addTaxonomy(kb, docs).then(enriched => {
        setCatalogs(prev => prev[kb] === docs ? { ...prev, [kb]: enriched } : prev);
      }).catch(e => setError(message(e))).finally(() => fetchingTopics.current.delete(kb));
    }
  }, [catalogs, mode, open]);
  const mutable = !busy && !saved && !review;
  const origins = new Set(files.map(f => f.origin));
  const input = filter.trim().toLocaleLowerCase();

  useEffect(() => {
    let active = true;
    const off = onApiAuthRequired(() => { setLocked(true); previewEpoch.current++; });
    knowledgeBases.list().then(list => {
      if (active) setBases(list.knowledge_bases.filter(k => k.lifecycle === "active" || k.kind === "configured"));
    }).catch(e => { if (active) setError(message(e)); }).finally(() => { if (active) setInitial(false); });
    request<{ scopes: Scope[] }>("/scopes", unbound).then(data => {
      if (active) { setScopes(data.scopes); setAccess(""); }
    }).catch(e => { if (active) setAccess(/verified person/i.test(message(e)) ?
      "Sign in with a personal account to save a private knowledge base." : message(e)); });
    return () => { active = false; off(); };
  }, []);

  function inspect(node: Focus) {
    focused.current = node.id;
    setFocus(node); setHits(null);
    const epoch = ++previewEpoch.current;
    setPreview("");
    if (!node.file) return;
    setPreview("Opening file…");
    void previewFile(node.kb, node.file).then(text => {
      if (epoch === previewEpoch.current) setPreview(text || "No readable text was returned.");
    }).catch(e => { if (epoch === previewEpoch.current) setPreview(message(e)); });
  }
  function toggle(id: string) {
    setOpen(prev => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }
  async function expandBase(kb: KnowledgeBaseEntry, node: Focus) {
    inspect(node);
    if (open.has(node.id) || catalogs[kb.id]) { toggle(node.id); return; }
    if (loading.has(kb.id)) return;
    setError("");
    setLoading(prev => new Set(prev).add(kb.id));
    try {
      const docs = await loadCatalog(kb.id);
      setCatalogs(prev => ({ ...prev, [kb.id]: docs }));
      setOpen(prev => new Set(prev).add(node.id));
      if (focused.current === node.id) inspect({ ...node, files: docs.map(doc => ({ ...doc, origin: kb.id })) });
    } catch (e) { setError(message(e)); }
    finally { setLoading(prev => { const next = new Set(prev); next.delete(kb.id); return next; }); }
  }
  function change(members: Member[], remove = false) {
    if (!mutable) return;
    setError("");
    setChosen(prev => {
      const next = new Map(prev);
      for (const member of members) {
        if (remove) next.delete(identity(member)); else next.set(identity(member), member);
      }
      return next;
    });
  }
  function reset() {
    setChosen(new Map()); setName(""); setReview(null); setFocus(null); focused.current = ""; previewEpoch.current++; setPreview(""); setSaved(""); setHits(null);
    setError(""); setShowFiles(false); setQuery("");
  }
  async function run(label: string, fn: () => Promise<void>) {
    if (busy) return;
    setBusy(label); setError("");
    try { await fn(); } catch (e) { setError(message(e)); } finally { setBusy(""); }
  }
  function loadSaved(id: string) {
    if (!id) return;
    void run("Opening knowledge base…", async () => {
      const data = await request<DocumentSet>("/scopes/" + encodeURIComponent(id) + "/explain", unbound);
      reset(); setSaved(id); setName(id);
      setChosen(new Map(data.documents[id].map(doc => [identity(doc), doc])));
      setShowFiles(true); setFilter("");
    });
  }
  function plan() {
    const id = name.trim();
    if (id.includes("/")) { setError("Choose a name without a slash."); return; }
    if (!id || !files.length) return;
    void run("Checking file access…", async () => {
      const body = { changes: { [id]: selectionExpression(files) }, expected: { [id]: 0 }, idempotency_key: crypto.randomUUID() };
      const data = await post<DocumentSet & { plan_id: string; token: string }>("/scope-plans", body);
      const current = data.documents[id];
      if (current.length !== files.length || current.some(f => !chosen.has(identity(f)))) {
        throw new Error("The available files changed. Refresh the catalog and review the selection again.");
      }
      setReview({ body, token: data.token, plan_id: data.plan_id, files: current });
      setShowFiles(true);
    });
  }
  function apply() {
    if (!review) return;
    void run("Building knowledge base…", async () => {
      const id = name.trim();
      const result = await post<{ revisions: Record<string, number> }>("/scope-plans/" + encodeURIComponent(review.plan_id) + "/apply",
        { ...review.body, preview_token: review.token });
      setScopes(prev => [...prev.filter(s => s.id !== id), { id, revision: result.revisions[id] }]);
      setName(id); setSaved(id); setReview(null); setShowFiles(false);
    });
  }
  function search() {
    void run("Searching…", async () => {
      setHits(null);
      const result = await post<{ results: NonNullable<typeof hits> }>("/compositions/search",
        { composition_v1: true, composition_id: saved, query: query.trim(), limit: 10 });
      setHits(result.results || []);
    });
  }
  // Draw from the deepest visible selected branches to the draft. Collapsing
  // a branch rolls its connections up without changing file membership.
  useLayoutEffect(() => {
    const surface = board.current, target = destination.current, viewport = catalog.current;
    if (!surface || !target || !viewport) return;
    let frame = 0;
    function draw() {
      if (!surface || !target || !viewport) return;
      const root = surface.getBoundingClientRect(), end = target.getBoundingClientRect(), clip = viewport.getBoundingClientRect();
      const paths: string[] = [];
      for (const node of surface.querySelectorAll<HTMLElement>("[data-linked='true']")) {
        const box = node.getBoundingClientRect();
        const y = box.top + box.height / 2;
        if (y < clip.top || y > clip.bottom || box.right > clip.right + 1) continue;
        const x = box.right - root.left, finish = end.left - root.left, mid = (x + finish) / 2;
        if (finish <= x) continue;
        const top = y - root.top, bottom = end.top + Math.min(70, end.height / 2) - root.top;
        paths.push(`M${x},${top} C${mid},${top} ${mid},${bottom} ${finish},${bottom}`);
      }
      setLines(paths);
    }
    const update = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(draw); };
    const observer = new ResizeObserver(update);
    observer.observe(surface); observer.observe(target); observer.observe(viewport);
    viewport.addEventListener("scroll", update);
    update();
    return () => { cancelAnimationFrame(frame); observer.disconnect(); viewport.removeEventListener("scroll", update); };
  }, [chosen, open, trees, mode, filter, pages, bases, focus, review, saved, showFiles, locked]);

  function card(node: Focus, expanded: boolean, click: () => void, count?: number) {
    const selected = node.files.filter(file => chosen.has(identity(file))).length;
    const all = !!selected && selected === node.files.length && (node.kind !== "kb" || !!catalogs[node.kb]);
    const linked = selected > 0 && (!expanded || !!node.file);
    const label = node.file ? node.file.path : node.name;
    return <div className={`builder-card${focus?.id === node.id ? " focused" : ""}${selected ? " allocated" : ""}`}
      data-linked={linked} data-kind={node.kind}>
      <button type="button" className="builder-node" onClick={click} title={node.description || label}
        aria-expanded={node.file ? undefined : expanded} aria-pressed={node.file ? focus?.id === node.id : undefined}>
        <Glyph kind={node.kind} />
        <span><strong>{node.name}</strong><small>{loading.has(node.kb) ? "Loading…" :
          node.file ? (node.file.size == null ? "Preview file" : Math.max(1, Math.round(node.file.size / 1024)) + " KB · Preview") :
          plural(count ?? node.files.length)}{selected > 0 && " · " + selected + " linked"}</small></span>
        {!node.file && <span className="builder-chevron">{expanded ? "⌄" : "›"}</span>}
      </button>
      {node.files.length > 0 && (node.kind !== "kb" || !!catalogs[node.kb]) && <button type="button" className="builder-port" disabled={!mutable}
        aria-label={(all ? "Unlink " : "Connect ") + label} title={all ? "Remove from draft" : "Click to connect or drag to the new KB"}
        onPointerDown={e => {
          if (e.button !== 0 || all || !board.current) return;
          const rect = board.current.getBoundingClientRect();
          e.currentTarget.setPointerCapture(e.pointerId);
          const x = e.clientX - rect.left, y = e.clientY - rect.top;
          setDrag({ x, y, toX: x, toY: y, node });
        }}
        onPointerMove={e => {
          if (!drag || !board.current) return;
          const rect = board.current.getBoundingClientRect();
          setDrag({ ...drag, toX: e.clientX - rect.left, toY: e.clientY - rect.top });
        }}
        onPointerCancel={() => setDrag(null)}
        onPointerUp={e => {
          const box = destination.current?.getBoundingClientRect();
          if (drag && box && e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom) {
            if (focused.current !== drag.node.id) inspect(drag.node);
            change(drag.node.files);
          }
          setDrag(null);
        }}
        onClick={e => {
          const rect = e.currentTarget.getBoundingClientRect();
          if (e.detail && (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom)) return;
          if (focused.current !== node.id) inspect(node);
          change(node.files, all);
        }}>{all ? "✓" : "+"}</button>}
    </div>;
  }
  function children(kb: string, group: Map<string, Branch>, parent: string): React.ReactNode {
    const nodes = Array.from(group.values()).sort(order);
    const page = pages[parent] || 30;
    return <ul className="builder-branches">
      {nodes.slice(0, page).map(branch => {
        const node: Focus = { id: branch.key, name: branch.kind === "source" && branch.label.startsWith(kb + "~") ? branch.label.slice(kb.length + 1) : branch.label, kind: branch.kind, kb, files: Array.from(branch.files.values()),
          file: branch.file, description: branch.file?.description ?? (branch.kind === "topic" ?
            "This topic links the whole files in its branch, including those under nested headings." : undefined) };
        const expanded = open.has(branch.key);
        return <li key={branch.key}>{card(node, expanded, () => { inspect(node); if (!branch.file) toggle(branch.key); })}
          {expanded && !branch.file && children(kb, branch.children, branch.key)}
        </li>;
      })}
      {nodes.length > page && <li><button className="btn" onClick={() => setPages(p => ({ ...p, [parent]: page + 30 }))}>Show more ({nodes.length - page})</button></li>}
    </ul>;
  }
  if (locked) return <div className="page"><h1>Knowledge Builder</h1><p>Sign in to view your catalog.</p></div>;
  const visible = bases.filter(k => !input || [k.id, k.name, k.description].join(" ").toLocaleLowerCase().includes(input));
  const displayed = review?.files || files;
  const included = focus && focus.files.length > 0 && focus.files.every(f => chosen.has(identity(f)));
  return <div className="knowledge-builder">
    <header className="builder-header">
      <div><small>Workspace / Catalog</small><h1>Knowledge Builder</h1></div>
      <Link className="btn" to="/boards">Private boards</Link>
      <select aria-label="Open a composed knowledge base" disabled={!!busy || (!!files.length && !saved)} value={saved} onChange={e => loadSaved(e.target.value)}>
        <option value="">Open a built KB</option>
        {scopes.map(s => <option key={s.id} value={s.id}>{s.id}</option>)}
      </select>
      <button className="btn" disabled={!!busy} onClick={() => {
        if (saved || !files.length || window.confirm("Clear this draft and start a new knowledge base?")) reset();
      }}>New KB</button>
    </header>
    {error && <div className="builder-error" role="alert">{error} <button onClick={() => setError("")}>Dismiss</button></div>}
    <div className="builder-surface" ref={board}>
      <svg className="builder-links" aria-hidden="true">
        {lines.map((path, i) => <path key={i} d={path} />)}
        {drag && <path className="dragging" d={`M${drag.x} ${drag.y} L${drag.toX} ${drag.toY}`} />}
      </svg>
      <section className="builder-browser" aria-label="Knowledge catalog">
        <div className="builder-tools">
          <input type="search" placeholder="Find a knowledge base" aria-label="Find a knowledge base" value={filter} onChange={e => setFilter(e.target.value)} />
          <div>{(["Folders","Taxonomy"] as const).map(m => <button key={m} aria-pressed={mode === m} onClick={() => setMode(m)}>{m}</button>)}</div>
        </div>
        <div className="builder-tree" ref={catalog}>
          {mode === "Taxonomy" && <p className="builder-note">Topics use indexed headings. Files without headings appear under their source folders.</p>}
          {initial ? <p role="status">Loading catalog…</p> : !visible.length ? <p>No matching knowledge bases.</p> : null}
          {visible.map(kb => {
            const id = "kb:" + kb.id;
            const loaded = catalogs[kb.id];
            const connected = files.filter(f => f.origin === kb.id);
            const node: Focus = { id, kb: kb.id, name: kb.name, description: kb.description || undefined, kind: "kb",
              files: loaded ? loaded.map(doc => ({ ...doc, origin: kb.id })) : connected };
            const expanded = open.has(id);
            const waiting = mode === "Taxonomy" && loaded?.length && !loaded[0].taxonomy;
            return <div className="builder-root" key={kb.id}>
              {card(node, expanded, () => void expandBase(kb, node), catalogs[kb.id]?.length ?? kb.documents)}
              {expanded && (waiting ? <p role="status">Loading topics…</p> : trees.get(kb.id)?.size ? children(kb.id, trees.get(kb.id)!, id) : <p>No accessible files.</p>)}
            </div>;
          })}
        </div>
      </section>
      <div className="builder-dock">
        <div className={"builder-target" + (drag ? " accepting" : "")} ref={destination}>
          <small><Glyph kind="kb" /> {saved ? "Composed knowledge base" : review ? "Review selection" : "New knowledge base"}</small>
          {saved ? <h2>{saved}</h2> : <input aria-label="Knowledge base name" placeholder="Name your knowledge base" maxLength={128} disabled={!mutable}
            value={name} onChange={e => setName(e.target.value)} />}
          <button className="builder-count" onClick={() => setShowFiles(!showFiles)} aria-expanded={showFiles}>
            {plural(files.length)} from {origins.size} {origins.size === 1 ? "KB" : "KBs"} {showFiles ? "⌃" : "⌄"}
          </button>
          {showFiles && <div className="builder-members">{displayed.map(doc => <div key={identity(doc)}>
            <button onClick={() => inspect({id:identity(doc), file:doc, files:[doc], name:doc.path, kind:"file", kb:doc.origin})}>
              <strong>{doc.path}</strong><small>{doc.origin} / {doc.source}</small>
            </button>
            {mutable && <button aria-label={"Remove " + doc.path} onClick={() => change([doc], true)}>×</button>}
          </div>)}</div>}
          {access && <p>{access}</p>}
          {!saved && !review && <><p>Connect whole files with + or drag a connector here. The private KB follows source permissions.</p>
            <button className="builder-primary" disabled={!!access || !!busy || !files.length || !name.trim() || scopes.some(s => s.id === name.trim())} onClick={plan}>Review files</button>
            {scopes.some(s => s.id === name.trim()) && <p>This name is already in use.</p>}</>}
          {review && <><p>Only these files will be linked. New files in selected folders won’t be added automatically.</p>
            <div className="builder-actions"><button className="btn" disabled={!!busy} onClick={() => setReview(null)}>Back</button>
            <button className="builder-primary" disabled={!!busy} onClick={apply}>Build KB</button></div></>}
          {saved && <><div className="builder-actions"><button className="btn" disabled={!!busy} onClick={() => {
            setName(""); setSaved(""); setQuery(""); setHits(null);
          }}>Use as a starting point</button></div>
          <form onSubmit={e => { e.preventDefault(); if (query.trim() && !busy) search(); }}>
            <input aria-label="Search this KB" value={query} placeholder="Search this KB" onChange={e => setQuery(e.target.value)} />
            <button className="builder-primary" disabled={!query.trim() || !!busy}>Search</button>
          </form></>}
          {busy && <p role="status">{busy}</p>}
        </div>
        <aside className="builder-inspector" aria-label="Selection details">
          {hits && <div><button className="btn" onClick={() => setHits(null)}>Close results</button>
            <h2>{hits.length} results</h2>{hits.map((hit,i) => <article key={i}><strong>{hit.path}</strong><p>{hit.snippet || hit.text}</p></article>)}</div>}
          {!hits && (focus ? <>
            <small>{focus.kind === "kb" ? "Knowledge base" : focus.kind === "topic" ? "Taxonomy" : focus.kind} · {focus.kb}</small>
            <h2>{focus.name}</h2>
            {focus.description && <p>{focus.description}</p>}
            {focus.file && <p className="builder-path">{focus.file.source} / {focus.file.path}</p>}
            {mutable && focus.files.length > 0 && <button className="btn" onClick={() => change(focus.files, !!included)}>
              {included ? "Remove " : "Connect "}{plural(focus.files.length)}</button>}
            {focus.file ? <pre aria-label="File preview">{preview}</pre> :
              <p>{plural(focus.files.length)} in this selection. Each file is included once, even when it appears under several topics.</p>}
          </> : <><small>Inspector</small><h2>Explore the catalog</h2>
            <p>Open a KB, then expand a source, folder or topic. Select a file to read it before connecting it.</p></>)}
        </aside>
      </div>
    </div>
  </div>;
}
