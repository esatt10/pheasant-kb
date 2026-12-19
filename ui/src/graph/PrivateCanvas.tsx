import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { ApiError, request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { PrivateCompositions } from "./PrivateCompositions";
import { EvidenceHistory } from "./EvidenceHistory";
import "./privateCanvas.css";

type EvidenceRef = { task_id: string; generation: number; run_id: string; origin: string; document_id: string; chunk_id: string; source: string; path: string; sha256: string; chunk_sha256: string };
type Card = { id: string; composition_id?: string | null; knowledge_base?: string | null; evidence?: EvidenceRef; x: number; y: number };
type Edge = { id: string; from_id: string; to_id: string; label: string };
type Board = { id: string; revision: number; cards: Card[]; edges: Edge[]; selected: string[]; operation_id?: string };
type Scope = { id: string; revision: number };
type ScopePreview = { plan_id: string; apply_body: Record<string, unknown>; token: string; documents: Record<string, unknown[]> };
type Task = { id: string; composition_id: string; generation: number; status: string; server_now: string; created_at: string; expires_at: string };
type Passage = { origin?: string; source?: string; source_id?: string; path?: string; text?: string; snippet?: string };
type Answer = { answer?: string; results?: Passage[]; citations?: Passage[]; limitations?: string[]; run_id?: string };
type Receipt = { revision: number; occurrences: { origin: string; document_id: string; chunk_id: string; source: string; path: string; sha256: string; chunk_sha256: string; stages: string[]; permitted_paths: { source: string; path: string }[] }[] };
type Promotion = { promotion_id: string; target_id: string; preview_token: string; eligible_documents: number; documents: { origin: string; source: string; path: string; permitted_paths?: { source: string; path: string }[] }[] };
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const get = <T,>(path: string) => request<T>(path, unbound);
const post = <T,>(path: string, body: unknown) => request<T>(path, { ...unbound, method: "POST", body: JSON.stringify(body) });
const key = () => crypto.randomUUID();
const idPath = (value: string) => encodeURIComponent(value);
const title = (card: Card) => card.composition_id || card.knowledge_base || card.evidence?.path || card.id;

/** A private board only stores annotations. It never changes a knowledge base. */
export function PrivateCanvas({
  onExplore,
  initialUnion,
  initialQuestion,
}: {
  onExplore: () => void;
  initialUnion?: string[];
  initialQuestion?: string;
}) {
  const [boards, setBoards] = useState<Board[]>([]);
  const [board, setBoard] = useState<Board | null>(null);
  const [boardName, setBoardName] = useState("");
  const [bases, setBases] = useState<{ id: string; name: string }[]>([]);
  const [scopes, setScopes] = useState<Scope[]>([]);
  const [scopeName, setScopeName] = useState("");
  const [scopePreview, setScopePreview] = useState<ScopePreview | null>(null);
  const [kind, setKind] = useState<"knowledge_base" | "composition_id">("knowledge_base");
  const [origin, setOrigin] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [reason, setReason] = useState("");
  const [lastOperation, setLastOperation] = useState("");
  const [zoom, setZoom] = useState(1);
  const [dragging, setDragging] = useState<{ id: string; x: number; y: number } | null>(null);
  const dragStart = useRef<{ id: string; x: number; y: number; clientX: number; clientY: number } | null>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const panStart = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const [task, setTask] = useState<Task | null>(null);
  const [taskInputs, setTaskInputs] = useState<{ bases: string[]; compositions: string[] }>({
    bases: initialUnion ?? [],
    compositions: [],
  });
  const [clock, setClock] = useState(() => Date.now());
  const clockAnchor = useRef<{ server: number; client: number } | null>(null);
  const [query, setQuery] = useState(initialQuestion ?? "");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [promotionName, setPromotionName] = useState("");
  const [promotion, setPromotion] = useState<Promotion | null>(null);
  const [promotionOperation, setPromotionOperation] = useState("");
  const [busy, setBusy] = useState(false);
  const [readPending, setReadPending] = useState(false);
  const readEpoch = useRef(0);
  const [pendingOperation, setPendingOperation] = useState<{ boardId: string; body: { expected_revision: number; operation_id: string; action: Record<string, unknown> } } | null>(null);
  const [conflict, setConflict] = useState("");
  const editBusy = busy || Boolean(pendingOperation);
  useEffect(() => {
    const invalidate = () => { readEpoch.current += 1; setReadPending(false); setAnswer(null); setReceipt(null); setPendingOperation(null); setBoard(null); setTask(null); setPromotion(null); };
    window.addEventListener("pheasant:local-auth-changed", invalidate);
    window.addEventListener("pheasant:api-auth-changed", invalidate);
    window.addEventListener("pheasant:api-auth-required", invalidate);
    return () => { readEpoch.current += 1; window.removeEventListener("pheasant:local-auth-changed", invalidate); window.removeEventListener("pheasant:api-auth-changed", invalidate); window.removeEventListener("pheasant:api-auth-required", invalidate); };
  }, []);
  useEffect(() => {
    readEpoch.current += 1; setReadPending(false);
    return () => { readEpoch.current += 1; };
  }, [board?.id, task?.id, task?.generation, task?.status]);
  const [error, setError] = useState("");

  const boardPath = board ? `/pilot/boards/${idPath(board.id)}` : "";
  const refreshBoards = async () => setBoards((await get<{ boards: Board[] }>("/pilot/boards")).boards);
  const refreshChoices = async () => {
    const [list, available] = await Promise.all([knowledgeBases.list(), get<{ scopes: Scope[] }>("/scopes")]);
    setBases(
      list.knowledge_bases
        .filter(
          (b) =>
            (b.kind === "configured" || b.lifecycle === "active") &&
            b.composition_mode !== "reference" &&
            b.kind !== "composed" &&
            b.kind !== "task",
        )
        .map((b) => ({ id: b.id, name: b.name })),
    );
    setScopes(available.scopes);
  };
  useEffect(() => {
    void Promise.all([refreshBoards(), refreshChoices()]).catch((e: unknown) => setError(e instanceof Error ? e.message : "Canvas unavailable"));
  }, []);
  useEffect(() => {
    if (!task || task.status !== "active") return;
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [task]);
  useEffect(() => {
    if (!board || busy) return;
    let current = true;
    const verify = async () => {
      try {
        const next = await get<Board>(`/pilot/boards/${idPath(board.id)}`);
        if (current) setBoard((old) => old?.id === next.id && next.revision >= old.revision ? next : old);
        if (task?.status === "active") {
          const latest = await get<Task>(`/pilot/tasks/${idPath(task.id)}`);
          if (current && (latest.status !== "active" || latest.generation !== task.generation)) {
            readEpoch.current += 1; setReadPending(false); setTask(null); setAnswer(null); setReceipt(null); setPromotion(null);
            setError("The task ended or changed. Start a new task to continue.");
          }
        }
      } catch {
        if (current) { setBoard(null); setTask(null); setAnswer(null); setReceipt(null); setPromotion(null); setError("Canvas access or the frozen task scope changed. Reopen the board to continue."); }
      }
    };
    const timer = window.setInterval(() => void verify(), 10_000);
    return () => { current = false; window.clearInterval(timer); };
  }, [board?.id, task?.id, task?.status, task?.generation, busy]);
  const acceptTask = (next: Task) => {
    readEpoch.current += 1; setReadPending(false);
    clockAnchor.current = { server: Date.parse(next.server_now), client: Date.now() };
    setClock(Date.now()); setTask(next);
  };
  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await work(); }
    catch (e) {
      setError(e instanceof Error ? e.message : "Request failed");
      // A failed re-read clears private data when access was withdrawn.
      if (boardPath) { try { setBoard(await get<Board>(boardPath)); } catch { setBoard(null); setTask(null); setAnswer(null); setReceipt(null); setPromotion(null); } }
      if (taskPath) { try { acceptTask(await get<Task>(taskPath)); } catch { setTask(null); setAnswer(null); setReceipt(null); setPromotion(null); } }
    } finally { setBusy(false); }
  };
  const operate = async (action: Record<string, unknown>) => {
    if (!board) return;
    await submitOperation({ boardId: board.id, body: { expected_revision: board.revision, operation_id: key(), action } });
  };
  const submitOperation = async (pending: { boardId: string; body: { expected_revision: number; operation_id: string; action: Record<string, unknown> } }) => {
    try {
      const next = await post<Board>(`/pilot/boards/${idPath(pending.boardId)}/operations`, pending.body);
      setBoard((old) => old?.id === next.id && old.revision > next.revision ? old : next); setLastOperation(pending.body.operation_id); setScopePreview(null); setPendingOperation(null); setConflict("");
    } catch (e) {
      if (e instanceof ApiError && e.status < 500) {
        setPendingOperation(null);
        if (e.status === 409 || /revision|conflict/i.test(e.message)) setConflict("The board changed. Review the current board before making this change again.");
      } else setPendingOperation(pending);
      throw e;
    }
  };
  const readTask = async (mode: "search" | "ask") => {
    if (!task || !board || readPending) return;
    const epoch = ++readEpoch.current;
    const anchor = clockAnchor.current;
    const expires = Date.parse(task.expires_at);
    const valid = () => readEpoch.current === epoch && Boolean(anchor) && Number.isFinite(expires) && anchor!.server + Date.now() - anchor!.client < expires;
    setReadPending(true); setError(""); setAnswer(null); setReceipt(null);
    try {
      const result = await post<Answer>(`${taskPath}/${mode}`, mode === "search" ? { expected_generation: task.generation, query, limit: 10 } : { expected_generation: task.generation, question: query, limit: 3 });
      if (valid()) { setAnswer(result); setReceipt(null); }
    } catch (e) {
      if (valid()) setError(e instanceof Error ? e.message : "Request failed");
    } finally { if (readEpoch.current === epoch) setReadPending(false); }
  };
  const position = (card: Card) => dragging?.id === card.id ? dragging : card;
  const selectedCompositions = board?.cards.filter((card) => board.selected.includes(card.id) && card.composition_id) || [];
  const selectedBases = [...new Set(board?.cards.filter((card) => board.selected.includes(card.id) && card.knowledge_base).map((card) => card.knowledge_base!) || [])];
  const selectedCompositionIds = [...new Set(selectedCompositions.map((card) => card.composition_id!))];
  const newBases = selectedBases.filter((id) => !taskInputs.bases.includes(id));
  const newCompositions = selectedCompositionIds.filter((id) => !taskInputs.compositions.includes(id));
  const remaining = task?.status === "active" && clockAnchor.current && Number.isFinite(clockAnchor.current.server)
    ? Math.max(0, Math.ceil((Date.parse(task.expires_at) - (clockAnchor.current.server + clock - clockAnchor.current.client)) / 1000)) : null;
  const taskPath = task ? `/pilot/tasks/${idPath(task.id)}` : "";
  useEffect(() => {
    if (task?.status === "active" && remaining === 0) {
      readEpoch.current += 1; setReadPending(false); setTask(null); setAnswer(null); setReceipt(null); setPromotion(null);
      setError("The task expired. Start a new task to use the current scope.");
      if (boardPath) void get<Board>(boardPath).then(setBoard).catch(() => setBoard(null));
    }
  }, [task?.id, task?.status, remaining]);

  function beginDrag(event: ReactPointerEvent<HTMLButtonElement>, card: Card) {
    if (event.button !== 0 || editBusy) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    dragStart.current = { id: card.id, x: card.x, y: card.y, clientX: event.clientX, clientY: event.clientY };
  }
  function moveDrag(event: ReactPointerEvent<HTMLButtonElement>) {
    const start = dragStart.current;
    if (!start) return;
    setDragging({ id: start.id, x: Math.min(1040, Math.max(0, start.x + (event.clientX - start.clientX) / zoom)), y: Math.min(730, Math.max(0, start.y + (event.clientY - start.clientY) / zoom)) });
  }
  function endDrag(event: ReactPointerEvent<HTMLButtonElement>) {
    const start = dragStart.current;
    dragStart.current = null;
    if (!start) return;
    const x = Math.min(1040, Math.max(0, start.x + (event.clientX - start.clientX) / zoom));
    const y = Math.min(730, Math.max(0, start.y + (event.clientY - start.clientY) / zoom));
    setDragging(null);
    if (Math.abs(x - start.x) + Math.abs(y - start.y) > 2) void run(() => operate({ type: "move_card", id: start.id, x, y }));
  }

  const resultsRef = useRef<HTMLDivElement>(null);
  const evidenceRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const target = receipt ? evidenceRef.current : answer ? resultsRef.current : null;
    if (target) target.scrollIntoView({ block: "nearest" });
  }, [answer, receipt]);
  const [panel, setPanel] = useState("Selection");
  const [listMode, setListMode] = useState(false);
  const displayName = (card: Card) => bases.find((base) => base.id === card.knowledge_base)?.name || title(card);
  const selected = board?.cards.filter((card) => board.selected.includes(card.id)) ?? [];
  const taskActive = task?.status === "active" && remaining !== 0;
  const cardsById = new Map(board?.cards.map((card) => [card.id, card]));
  const toggleCard = (id: string) => {
    if (!board) return;
    if (!readPending) setPanel("Selection");
    void run(() => operate({ type: "select", ids: board.selected.includes(id)
      ? board.selected.filter((value) => value !== id) : [...board.selected, id] }));
  };
  return <div className="private-canvas">
    <header className="private-canvas__header">
      <div><small>Graph / Private canvas</small><h1>{board?.id || "Your workspaces"}</h1></div>
      {board && <span role="status">{busy ? "Working…" : `Revision ${board.revision}`}</span>}
      <button onClick={onExplore}>Explore graph</button>
    </header>
    {error && <div className="banner banner--error" role="alert">{error}</div>}
    {conflict && <div className="private-canvas__review" role="alert">{conflict} <button onClick={() => setConflict("")}>Dismiss</button></div>}
    {pendingOperation && <div className="private-canvas__review" role="status">The board change may have been saved. Retry the same request to confirm it. <button disabled={busy} onClick={() => void run(() => submitOperation(pendingOperation))}>Retry change</button></div>}
    <div className="private-canvas__toolbar">
      <label>Board <select disabled={editBusy} value={board?.id || ""} onChange={(e) => { const id = e.target.value; readEpoch.current += 1; setReadPending(false); setBoard(null); setTask(null); setAnswer(null); setReceipt(null); setPromotion(null); setScopePreview(null); setLastOperation(""); if (id) void run(async () => setBoard(await get<Board>(`/pilot/boards/${idPath(id)}`))); }}><option value="">Select a board</option>{boards.map((b) => <option key={b.id} value={b.id}>{b.id}</option>)}</select></label>
      <label>New board <input value={boardName} onChange={(e) => setBoardName(e.target.value)} /></label>
      <button disabled={editBusy || !boardName.trim()} onClick={() => void run(async () => { const next = await post<Board>("/pilot/boards", { id: boardName.trim() }); setBoard(next); setBoardName(""); setTask(null); setAnswer(null); setReceipt(null); setPromotion(null); setScopePreview(null); setLastOperation(""); await refreshBoards(); })}>Create board</button>
      <button disabled={editBusy || !board || !lastOperation} onClick={() => void run(async () => { await operate({ type: "undo", target_operation_id: lastOperation }); setLastOperation(""); })}>Undo last change</button>
    </div>
    {!board && <section className="board-library">
      <h2>{boards.length ? "Open a board" : "Start with a private board"}</h2>
      <p>Connect knowledge bases and ask questions without changing the sources.</p>
      {boards.map((entry) => <button key={entry.id} disabled={editBusy} onClick={() => void run(async () =>
        setBoard(await get<Board>(`/pilot/boards/${idPath(entry.id)}`)))}>{entry.id} →</button>)}
    </section>}
    {board && <div className="private-canvas__layout">
      <section className="private-canvas__main" aria-label="Canvas workspace">
        <div className="private-canvas__toolbar">
          <label>Card type <select value={kind} onChange={(e) => { setKind(e.target.value as typeof kind); setOrigin(""); }}><option value="knowledge_base">Knowledge base</option><option value="composition_id">Composition</option></select></label>
          <label>Source <select value={origin} onChange={(e) => setOrigin(e.target.value)}><option value="">Select</option>{(kind === "knowledge_base" ? bases.map((b) => ({ id: b.id, name: b.name })) : scopes.map((s) => ({ id: s.id, name: s.id }))).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <button disabled={editBusy || !origin} onClick={() => void run(() => operate({ type: "add_card", id: key(), [kind]: origin, x: 80 + (board.cards.length % 4) * 200, y: 80 + (Math.floor(board.cards.length / 4) % 5) * 130 }))}>Add card</button>
          <button onClick={() => setZoom((z) => Math.max(0.4, z - 0.2))} aria-label="Zoom out">−</button><span>{Math.round(zoom * 100)}%</span><button onClick={() => setZoom((z) => Math.min(2, z + 0.2))} aria-label="Zoom in">+</button><button onClick={() => { const box = viewport.current; if (box) { setZoom(Math.max(0.2, Math.min(1, box.clientWidth / 1200, box.clientHeight / 800))); box.scrollTo(0, 0); } }}>Fit</button>
          <button aria-pressed={listMode} onClick={() => setListMode(!listMode)}>{listMode ? "Canvas" : "List"}</button>
        </div>
        <div hidden={listMode} ref={viewport} className="private-canvas__viewport" tabIndex={0} aria-label="Canvas; drag the background or scroll to pan. Cards can also be selected and moved in the card list." onPointerDown={(event) => { if (event.button !== 0 || (event.target as Element).closest(".private-canvas__card")) return; event.currentTarget.setPointerCapture(event.pointerId); panStart.current = { x: event.clientX, y: event.clientY, left: event.currentTarget.scrollLeft, top: event.currentTarget.scrollTop }; }} onPointerMove={(event) => { const p = panStart.current; if (p) { event.currentTarget.scrollLeft = p.left - (event.clientX - p.x); event.currentTarget.scrollTop = p.top - (event.clientY - p.y); } }} onPointerUp={() => { panStart.current = null; }} onPointerCancel={() => { panStart.current = null; }}>
          <div className="private-canvas__world" style={{ width: 1200 * zoom, height: 800 * zoom }}>
            <div className="private-canvas__plane" style={{ transform: `scale(${zoom})` }}>
              {!board.cards.length && <div className="canvas-hint">Choose a source above and add your first card.</div>}
              <svg className="private-canvas__edges" width="1200" height="800" aria-hidden="true">{board.edges.map((edge) => { const a = cardsById.get(edge.from_id); const b = cardsById.get(edge.to_id); if (!a || !b) return null; const p = position(a); const q = position(b); return <g key={edge.id}><line x1={p.x + 80} y1={p.y + 35} x2={q.x + 80} y2={q.y + 35} /><text x={(p.x + q.x) / 2 + 80} y={(p.y + q.y) / 2 + 25}>{edge.label}</text></g>; })}</svg>
              {board.cards.map((card) => { const p = position(card); return <div className={`private-canvas__card${board.selected.includes(card.id) ? " is-selected" : ""}`} key={card.id} style={{ left: p.x, top: p.y }}>
                <button type="button" className="private-canvas__handle" onPointerDown={(e) => beginDrag(e, card)} onPointerMove={moveDrag} onPointerUp={endDrag} onPointerCancel={() => { dragStart.current = null; setDragging(null); }} aria-label={`Move ${displayName(card)} by dragging`}>⋮⋮</button>
                <button type="button" className="private-canvas__select" data-kind={card.evidence ? "evidence" : card.composition_id ? "composition" : "base"} aria-pressed={board.selected.includes(card.id)} disabled={editBusy} onClick={() => toggleCard(card.id)}><small>{card.evidence ? "Task evidence" : card.composition_id ? "Composition" : "Knowledge base"}</small><strong>{displayName(card)}</strong></button>
              </div>; })}
            </div>
          </div>
        </div>
        <details open={listMode} onToggle={(e) => setListMode(e.currentTarget.open)}><summary>Card list and keyboard controls</summary><p className="muted small">Choose a card, then use the move buttons. Selection is saved with the board.</p>{board.cards.map((card) => <div className="private-canvas__list-row" key={card.id}><button disabled={editBusy} onClick={() => toggleCard(card.id)} aria-pressed={board.selected.includes(card.id)}>{displayName(card)}</button>{[["←", -20, 0], ["↑", 0, -20], ["↓", 0, 20], ["→", 20, 0]].map(([label, dx, dy]) => <button key={String(label)} aria-label={`Move ${displayName(card)} ${label}`} disabled={editBusy} onClick={() => void run(() => operate({ type: "move_card", id: card.id, x: Math.min(1040, Math.max(0, card.x + Number(dx))), y: Math.min(730, Math.max(0, card.y + Number(dy))) }))}>{label}</button>)}<button disabled={editBusy} onClick={() => void run(() => operate({ type: "remove_card", id: card.id }))}>Remove</button></div>)}</details>
      </section>
      <aside className="private-canvas__side" aria-label="Inspector">
        <div className="inspector-tabs">{["Selection", "Ask", "Scopes"].map((name) =>
          <button key={name} aria-pressed={panel === name} onClick={() => setPanel(name)}>{name}</button>)}</div>
        <div hidden={panel !== "Selection"}>
          <h2>{selected.length} selected</h2>
          {!selected.length && <p>Choose cards on the canvas or in the list to connect them or start a task.</p>}
          {selected.map((card) => <button className="selection-card" key={card.id} disabled={editBusy} onClick={() => toggleCard(card.id)}>{displayName(card)} ×</button>)}
          <button className="canvas-primary" onClick={() => setPanel("Ask")}>Ask about selection →</button>
        <details><summary>Connect cards</summary>
          {selected.length === 2 && <button onClick={() => { setFrom(selected[0].id); setTo(selected[1].id); }}>Use selected pair</button>}<label>From <select value={from} onChange={(e) => setFrom(e.target.value)}><option value="">Select</option>{board.cards.map((c) => <option key={c.id} value={c.id}>{title(c)}</option>)}</select></label><label>To <select value={to} onChange={(e) => setTo(e.target.value)}><option value="">Select</option>{board.cards.map((c) => <option key={c.id} value={c.id}>{title(c)}</option>)}</select></label><label>Reason <input value={reason} onChange={(e) => setReason(e.target.value)} /></label><button disabled={editBusy || !from || !to || from === to || !reason.trim()} onClick={() => void run(async () => { await operate({ type: "add_edge", id: key(), from_id: from, to_id: to, label: reason.trim() }); setReason(""); })}>Connect</button>{board.edges.map((e) => <p key={e.id}>{title(board.cards.find((c) => c.id === e.from_id) || { id: e.from_id, x: 0, y: 0 })} → {title(board.cards.find((c) => c.id === e.to_id) || { id: e.to_id, x: 0, y: 0 })}: {e.label} <button disabled={editBusy} onClick={() => void run(() => operate({ type: "remove_edge", id: e.id }))}>Remove</button></p>)}</details>
        </div><div hidden={panel !== "Scopes"}><details><summary>Build a scope from selected knowledge bases</summary><p className="muted small">Selected: {selectedBases.length ? selectedBases.join(", ") : "none"}</p><label>Composition name <input value={scopeName} onChange={(e) => setScopeName(e.target.value)} /></label><button disabled={editBusy || !scopeName.trim() || selectedBases.length < 2} onClick={() => void run(async () => setScopePreview(await post<ScopePreview>("/scope-plans/union", { id: scopeName.trim(), origins: selectedBases, expected: 0, idempotency_key: key() })))}>Preview scope</button>{scopePreview && <div><p>Eligible documents: {Object.entries(scopePreview.documents).map(([id, docs]) => `${id}: ${docs.length}`).join(", ")}</p><button disabled={editBusy} onClick={() => void run(async () => { await post(`/scope-plans/${idPath(scopePreview.plan_id)}/apply`, { ...scopePreview.apply_body, preview_token: scopePreview.token }); setScopePreview(null); await refreshChoices(); })}>Save scope</button></div>}</details>
        <PrivateCompositions />
        <button onClick={() => void run(refreshChoices)}>Refresh compositions</button>
        </div><section hidden={panel !== "Ask"} className="task-inspector">
          <h2>Scoped task</h2>
          {!taskActive && <p className="muted small">Select knowledge bases or compositions to ask about them together. Your sources stay unchanged.</p>}
          {task && !taskActive && <p role="status">Task {task.status}. Temporary evidence is no longer available.</p>}
          {!taskActive && <button disabled={editBusy || (!selectedBases.length && !selectedCompositionIds.length)} onClick={() => void run(async () => { acceptTask(await post<Task>("/pilot/tasks", { id: key(), knowledge_bases: selectedBases, composition_ids: selectedCompositionIds, ttl_seconds: 120 })); setTaskInputs({ bases: selectedBases, compositions: selectedCompositionIds }); setAnswer(null); setReceipt(null); setPromotion(null); })} className="canvas-primary">Start 2-minute task</button>}
          {task && taskActive && <><div className="task-actions"><strong>{remaining === null ? "Active" : `${remaining}s remaining`}</strong><button disabled={editBusy || task.status !== "active" || remaining === 0} onClick={() => void run(async () => { readEpoch.current += 1; setReadPending(false); acceptTask(await post<Task>(`${taskPath}/extend`, { expected_generation: task.generation, ttl_seconds: 120 })); setAnswer(null); setReceipt(null); setPromotion(null); setBoard(await get<Board>(boardPath)); })}>Extend 2 min</button> <button disabled={editBusy || task.status !== "active"} onClick={() => void run(async () => { readEpoch.current += 1; setReadPending(false); acceptTask(await post<Task>(`${taskPath}/end`, { expected_generation: task.generation })); setAnswer(null); setReceipt(null); setPromotion(null); setBoard(await get<Board>(boardPath)); })}>End task</button></div>
            <p className="muted small">In this task · {[...taskInputs.bases, ...taskInputs.compositions].join(", ")}</p>{(newBases.length > 0 || newCompositions.length > 0) && <button disabled={editBusy} onClick={() => void run(async () => { readEpoch.current += 1; setReadPending(false); acceptTask(await post<Task>(`${taskPath}/extend`, { expected_generation: task.generation, ttl_seconds: 120, add_knowledge_bases: newBases, add_composition_ids: newCompositions })); setTaskInputs({ bases: [...taskInputs.bases, ...newBases], compositions: [...taskInputs.compositions, ...newCompositions] }); setAnswer(null); setReceipt(null); setPromotion(null); setBoard(await get<Board>(boardPath)); })}>Add selected inputs</button>}
            <details><summary>Save task scope as a composition</summary><label>New composition name <input value={promotionName} onChange={(e) => { setPromotionName(e.target.value); setPromotion(null); }} /></label><button disabled={editBusy || !promotionName.trim() || task.status !== "active" || remaining === 0} onClick={() => void run(async () => setPromotion(await post<Promotion>(`${taskPath}/promotion-preview`, { expected_generation: task.generation, promotion_id: key(), target_id: promotionName.trim() })))}>Review scope</button>{promotion && <div><p>{promotion.eligible_documents} eligible documents will be saved to {promotion.target_id}.</p><ul>{promotion.documents.map((doc, i) => <li key={i}>{doc.origin}: {doc.source} / {doc.path}{(doc.permitted_paths || []).map((path, j) => <span key={j}> · {path.source} / {path.path}</span>)}</li>)}</ul><button disabled={editBusy} onClick={() => void run(async () => { const applied = await post<{ operation_id: string }>(`${taskPath}/promotion-apply`, { expected_generation: task.generation, promotion_id: promotion.promotion_id, preview_token: promotion.preview_token }); setPromotionOperation(applied.operation_id); setPromotion(null); await refreshChoices(); })}>Save reviewed scope</button></div>}</details>
            <label>Search or ask <textarea value={query} onChange={(e) => setQuery(e.target.value)} /></label><div className="task-actions"><button disabled={busy || readPending || !query.trim() || task.status !== "active" || remaining === 0} onClick={() => void readTask("search")}>Search</button> <button disabled={busy || readPending || !query.trim() || task.status !== "active" || remaining === 0} onClick={() => void readTask("ask")}>Ask</button></div>{readPending && <span className="private-canvas__pending" role="status">Searching the task…</span>}
          </>}
          {taskActive && answer && <div ref={resultsRef} className="scope-results">{answer.answer && <p style={{ whiteSpace: "pre-wrap" }}>{answer.answer}</p>}{answer.run_id && task && <button disabled={editBusy || task.status !== "active" || remaining === 0} onClick={() => void run(async () => {
              const epoch = readEpoch.current;
              const evidence = await get<Receipt>(`${taskPath}/evidence/${idPath(answer.run_id!)}?generation=${task.generation}`);
              if (epoch === readEpoch.current) setReceipt(evidence);
            })}>View evidence</button>}{(answer.limitations || []).map((line) => <p className="muted small" key={line}>{line}</p>)}<p className="muted small">Results use reduced lexical coverage.</p>{[...(answer.results || []), ...(answer.citations || [])].map((p, i) => <div key={i}><strong>{p.origin}</strong> {p.source || p.source_id} / {p.path}<p>{p.snippet || p.text}</p></div>)}</div>}
          {taskActive && receipt && <div ref={evidenceRef} className="scope-results"><p>Scope revision {receipt.revision}</p>{receipt.occurrences.map((item, i) => <div key={i}><p>{item.origin} · {item.source} / {item.path} ({item.stages.join(", ")})</p>{item.permitted_paths.map((p, j) => <p className="muted small" key={j}>{p.source} / {p.path}</p>)}{task && answer?.run_id && <button disabled={editBusy || task.status !== "active" || remaining === 0} onClick={() => void run(() => operate({ type: "add_card", id: key(), x: 100 + (board.cards.length % 4) * 200, y: 100 + (Math.floor(board.cards.length / 4) % 5) * 130, evidence: { task_id: task.id, generation: task.generation, run_id: answer.run_id, origin: item.origin, document_id: item.document_id, chunk_id: item.chunk_id, source: item.source, path: item.path, sha256: item.sha256, chunk_sha256: item.chunk_sha256 } }))}>Place evidence on canvas</button>}</div>)}</div>}
          {task?.status === "active" && remaining !== 0 && <EvidenceHistory key={`${task.id}:${task.generation}`} task={{ id: task.id, generation: task.generation }} />}
        </section>
        {promotionOperation && <button disabled={editBusy} onClick={() => void run(async () => { await post(`/scope-operations/${idPath(promotionOperation)}/undo`, { idempotency_key: key() }); setPromotionOperation(""); await refreshChoices(); })}>Undo saved scope</button>}
      </aside>
    </div>}
  </div>;
}
