import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { ApiError, request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { PrivateCompositions } from "./PrivateCompositions";
import { EvidenceHistory } from "./EvidenceHistory";
import "./privateCanvas.css";
import { Button, Select, TextArea, TextInput } from "../components/form";

type EvidenceRef = { task_id: string; generation: number; run_id: string; origin: string; document_id: string; chunk_id: string; source: string; path: string; sha256: string; chunk_sha256: string };
type Assertion = { type: "claim" | "decision" | "question" | "risk" | "note"; text: string; status: string; excerpt?: string | null };
type Card = { id: string; composition_id?: string | null; knowledge_base?: string | null; evidence?: EvidenceRef; assertion?: Assertion; x: number; y: number };
type EdgeRelation = "supports" | "contradicts" | "depends_on" | "refines" | "relates_to";
type Edge = { id: string; from_id: string; to_id: string; label: string; relation?: EdgeRelation };
type Board = { id: string; revision: number; cards: Card[]; edges: Edge[]; selected: string[]; operation_id?: string; can_undo?: boolean; can_redo?: boolean; undo_operation_id?: string | null; redo_operation_id?: string | null };
type Proposal = { proposal_id: string; proposer: string; summary: string; actions: Record<string, unknown>[]; status: string; created_at: string };
type Scope = { id: string; revision: number };
type ScopePreview = { plan_id: string; apply_body: Record<string, unknown>; token: string; documents: Record<string, unknown[]> };
type Task = { id: string; composition_id: string; generation: number; status: string; server_now: string; created_at: string; expires_at: string };
type Passage = { origin?: string; source?: string; source_id?: string; path?: string; text?: string; snippet?: string };
type Answer = { answer?: string; results?: Passage[]; citations?: Passage[]; limitations?: string[]; run_id?: string };
type Receipt = { revision: number; occurrences: { origin: string; document_id: string; chunk_id: string; source: string; path: string; sha256: string; chunk_sha256: string; stages: string[]; permitted_paths: { source: string; path: string }[] }[] };
type Promotion = { promotion_id: string; target_id: string; preview_token: string; eligible_documents: number; documents: { origin: string; source: string; path: string; permitted_paths?: { source: string; path: string }[] }[] };
type BufferedOp = { boardId: string; body: { expected_revision: number; operation_id: string; action: Record<string, unknown> } };

const RELATIONS: EdgeRelation[] = ["supports", "contradicts", "depends_on", "refines", "relates_to"];
const ASSERTION_TYPES: Assertion["type"][] = ["claim", "decision", "question", "risk", "note"];
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const get = <T,>(path: string, signal?: AbortSignal) => request<T>(path, { ...unbound, signal });
const post = <T,>(path: string, body: unknown, signal?: AbortSignal) => request<T>(path, { ...unbound, method: "POST", body: JSON.stringify(body), signal });
const key = () => crypto.randomUUID();
const idPath = (value: string) => encodeURIComponent(value);
const title = (card: Card) => card.composition_id || card.knowledge_base || card.assertion?.text.slice(0, 48) || card.evidence?.path || card.id;
const offlineKey = (boardId: string) => `pheasant.canvas.offline.${boardId}`;

export function PrivateCanvas({ onExplore, initialUnion, initialQuestion }: { onExplore: () => void; initialUnion?: string[]; initialQuestion?: string }) {
  const [boards, setBoards] = useState<Board[]>([]);
  const [sharedWorkspace, setSharedWorkspace] = useState(false);
  const [board, setBoard] = useState<Board | null>(null);
  const [boardName, setBoardName] = useState("");
  const [bases, setBases] = useState<{ id: string; name: string }[]>([]);
  const [scopes, setScopes] = useState<Scope[]>([]);
  const [scopeName, setScopeName] = useState("");
  const [scopePreview, setScopePreview] = useState<ScopePreview | null>(null);
  const [kind, setKind] = useState<"knowledge_base" | "composition_id" | "assertion">("knowledge_base");
  const [origin, setOrigin] = useState("");
  const [assertionType, setAssertionType] = useState<Assertion["type"]>("claim");
  const [assertionText, setAssertionText] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [edgeRelation, setEdgeRelation] = useState<EdgeRelation>("supports");
  const [reason, setReason] = useState("");
  const [zoom, setZoom] = useState(1);
  const [dragging, setDragging] = useState<{ id: string; x: number; y: number } | null>(null);
  const dragStart = useRef<{ id: string; x: number; y: number; clientX: number; clientY: number } | null>(null);
  const [connectWire, setConnectWire] = useState<{ fromId: string; x1: number; y1: number; x2: number; y2: number } | null>(null);
  const [pendingConnect, setPendingConnect] = useState<{ fromId: string; toId: string } | null>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const panStart = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const [task, setTask] = useState<Task | null>(null);
  const [taskInputs, setTaskInputs] = useState<{ bases: string[]; compositions: string[] }>({ bases: initialUnion ?? [], compositions: [] });
  const [clock, setClock] = useState(() => Date.now());
  const clockAnchor = useRef<{ server: number; client: number } | null>(null);
  const [query, setQuery] = useState(initialQuestion ?? "");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [promotionName, setPromotionName] = useState("");
  const [promotion, setPromotion] = useState<Promotion | null>(null);
  const [promotionOperation, setPromotionOperation] = useState("");
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [busy, setBusy] = useState(false);
  const [readPending, setReadPending] = useState(false);
  const readEpoch = useRef(0);
  const readAbort = useRef<AbortController | null>(null);
  const [buffered, setBuffered] = useState<BufferedOp[]>([]);
  const [online, setOnline] = useState(() => navigator.onLine);
  const [sheetState, setSheetState] = useState<"peek" | "half" | "full">("half");
  const [conflict, setConflict] = useState("");
  const [error, setError] = useState("");
  const [panel, setPanel] = useState("Selection");
  const [listMode, setListMode] = useState(false);

  const zoomTier: "macro" | "standard" | "detail" = zoom < 0.55 ? "macro" : zoom >= 1.2 ? "detail" : "standard";
  const editBusy = busy;
  const boardPath = board ? `/pilot/boards/${idPath(board.id)}` : "";
  const taskPath = task ? `/pilot/tasks/${idPath(task.id)}` : "";

  const loadBuffer = (boardId: string) => {
    try { const raw = localStorage.getItem(offlineKey(boardId)); setBuffered(raw ? JSON.parse(raw) : []); } catch { setBuffered([]); }
  };
  const saveBuffer = (boardId: string, next: BufferedOp[]) => {
    setBuffered(next);
    try { localStorage.setItem(offlineKey(boardId), JSON.stringify(next)); } catch { }
  };

  const refreshBoards = async () => {
    const res = await get<{ boards: Board[]; shared?: boolean }>("/pilot/boards");
    setBoards(res.boards);
    setSharedWorkspace(Boolean(res.shared));
  };
  const refreshProposals = async (boardId: string) => {
    try { const res = await get<{ proposals: Proposal[] }>(`/pilot/boards/${idPath(boardId)}/proposals`); setProposals(res.proposals.filter((p) => p.status === "pending")); }
    catch { setProposals([]); }
  };
  const refreshChoices = async () => {
    const [list, available] = await Promise.all([knowledgeBases.list(), get<{ scopes: Scope[] }>("/scopes")]);
    setBases(list.knowledge_bases.filter((b) => (b.kind === "configured" || b.lifecycle === "active") && b.composition_mode !== "reference" && b.kind !== "composed" && b.kind !== "task").map((b) => ({ id: b.id, name: b.name })));
    setScopes(available.scopes);
  };

  useEffect(() => {
    const up = () => setOnline(true);
    const down = () => setOnline(false);
    window.addEventListener("online", up); window.addEventListener("offline", down);
    return () => { window.removeEventListener("online", up); window.removeEventListener("offline", down); };
  }, []);
  useEffect(() => {
    const invalidate = () => { readAbort.current?.abort(); readEpoch.current += 1; setReadPending(false); setAnswer(null); setReceipt(null); setBoard(null); setTask(null); setPromotion(null); };
    window.addEventListener("pheasant:local-auth-changed", invalidate);
    window.addEventListener("pheasant:api-auth-changed", invalidate);
    window.addEventListener("pheasant:api-auth-required", invalidate);
    return () => { readAbort.current?.abort(); readEpoch.current += 1; window.removeEventListener("pheasant:local-auth-changed", invalidate); window.removeEventListener("pheasant:api-auth-changed", invalidate); window.removeEventListener("pheasant:api-auth-required", invalidate); };
  }, []);
  useEffect(() => {
    void Promise.all([refreshBoards(), refreshChoices()]).catch((e: unknown) => setError(e instanceof Error ? e.message : "Canvas unavailable"));
  }, []);
  useEffect(() => {
    if (!board) return;
    loadBuffer(board.id);
    void refreshProposals(board.id);
  }, [board?.id]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!board || (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement)) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey && board.can_undo) {
        e.preventDefault(); void run(() => operate({ type: "undo", target_operation_id: board.undo_operation_id }));
      } else if ((e.ctrlKey || e.metaKey) && ((e.key.toLowerCase() === "z" && e.shiftKey) || e.key.toLowerCase() === "y") && board.can_redo) {
        e.preventDefault(); void run(() => operate({ type: "redo", target_operation_id: board.redo_operation_id }));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [board]);
  useEffect(() => {
    if (!task || task.status !== "active") return;
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [task]);

  const stopRead = () => {
    readEpoch.current += 1;
    readAbort.current?.abort();
    readAbort.current = null;
    setReadPending(false);
  };
  const acceptTask = (next: Task) => {
    stopRead();
    clockAnchor.current = { server: Date.parse(next.server_now), client: Date.now() };
    setClock(Date.now()); setTask(next);
  };
  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await work(); }
    catch (e) { setError(e instanceof Error ? e.message : "Request failed"); }
    finally { setBusy(false); }
  };
  const submitOperation = async (pending: BufferedOp) => {
    if (!navigator.onLine) {
      saveBuffer(pending.boardId, [...buffered, pending]);
      setError("Offline: change buffered locally.");
      return;
    }
    try {
      const next = await post<Board>(`/pilot/boards/${idPath(pending.boardId)}/operations`, pending.body);
      setBoard((old) => old?.id === next.id && old.revision > next.revision ? old : next);
      setScopePreview(null); setConflict("");
    } catch (e) {
      if (e instanceof ApiError && e.status < 500) {
        if (e.status === 409 || /revision|conflict/i.test(e.message)) setConflict("The board changed. Refresh before retrying.");
        throw e;
      }
      saveBuffer(pending.boardId, [...buffered, pending]);
      throw new Error("Connection lost: change buffered for replay.");
    }
  };
  const operate = async (action: Record<string, unknown>) => {
    if (!board) return;
    await submitOperation({ boardId: board.id, body: { expected_revision: board.revision, operation_id: key(), action } });
  };
  const syncBuffered = async () => {
    if (!board || !buffered.length) return;
    let remaining = [...buffered];
    let current = board;
    while (remaining.length) {
      const item = remaining[0];
      const next = await post<Board>(`/pilot/boards/${idPath(item.boardId)}/operations`, { ...item.body, expected_revision: current.revision });
      current = next; remaining = remaining.slice(1);
    }
    setBoard(current); saveBuffer(board.id, []);
  };
  const readTask = async (mode: "search" | "ask") => {
    if (!task || !board || readPending) return;
    stopRead();
    const controller = new AbortController();
    readAbort.current = controller;
    const epoch = ++readEpoch.current;
    setReadPending(true); setError(""); setAnswer(null); setReceipt(null);
    try {
      const result = await post<Answer>(`${taskPath}/${mode}`, mode === "search" ? { expected_generation: task.generation, query, limit: 10 } : { expected_generation: task.generation, question: query, limit: 3 }, controller.signal);
      if (readEpoch.current === epoch) { setAnswer(result); setReceipt(null); }
    } catch (e) {
      if (readEpoch.current === epoch && (e as Error)?.name !== "AbortError") setError(e instanceof Error ? e.message : "Request failed");
    } finally { if (readEpoch.current === epoch) { readAbort.current = null; setReadPending(false); } }
  };

  const position = (card: Card) => dragging?.id === card.id ? dragging : card;
  const selectedBases = [...new Set(board?.cards.filter((c) => board.selected.includes(c.id) && c.knowledge_base).map((c) => c.knowledge_base!) || [])];
  const selectedCompositionIds = [...new Set(board?.cards.filter((c) => board.selected.includes(c.id) && c.composition_id).map((c) => c.composition_id!) || [])];
  const remaining = task?.status === "active" && clockAnchor.current ? Math.max(0, Math.ceil((Date.parse(task.expires_at) - (clockAnchor.current.server + clock - clockAnchor.current.client)) / 1000)) : null;
  const taskActive = task?.status === "active" && remaining !== 0;
  const cardsById = new Map(board?.cards.map((card) => [card.id, card]));
  const displayName = (card: Card) => bases.find((b) => b.id === card.knowledge_base)?.name || title(card);
  const selected = board?.cards.filter((card) => board.selected.includes(card.id)) ?? [];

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
    const start = dragStart.current; dragStart.current = null; if (!start) return;
    const x = Math.min(1040, Math.max(0, start.x + (event.clientX - start.clientX) / zoom));
    const y = Math.min(730, Math.max(0, start.y + (event.clientY - start.clientY) / zoom));
    setDragging(null);
    if (Math.abs(x - start.x) + Math.abs(y - start.y) > 2) void run(() => operate({ type: "move_card", id: start.id, x, y }));
  }
  function beginConnect(event: ReactPointerEvent<HTMLButtonElement>, card: Card) {
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    setConnectWire({ fromId: card.id, x1: card.x + 160, y1: card.y + 35, x2: card.x + 180, y2: card.y + 35 });
  }
  function moveConnect(event: ReactPointerEvent<HTMLButtonElement>) {
    if (!connectWire || !viewport.current) return;
    const box = viewport.current.getBoundingClientRect();
    setConnectWire({ ...connectWire, x2: (event.clientX - box.left + viewport.current.scrollLeft) / zoom, y2: (event.clientY - box.top + viewport.current.scrollTop) / zoom });
  }
  function endConnect(event: ReactPointerEvent<HTMLButtonElement>) {
    if (!connectWire) return;
    const el = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-card-id]") as HTMLElement | null;
    const targetId = el?.dataset.cardId;
    if (targetId && targetId !== connectWire.fromId) setPendingConnect({ fromId: connectWire.fromId, toId: targetId });
    setConnectWire(null);
  }
  const toggleCard = (id: string) => {
    if (!board) return;
    void run(() => operate({ type: "select", ids: board.selected.includes(id) ? board.selected.filter((v) => v !== id) : [...board.selected, id] }));
  };

  return <div className={`private-canvas zoom-${zoomTier}`}>
    <header className="private-canvas__header">
      <div><small>Graph / Canvas · {zoomTier} ({Math.round(zoom * 100)}%){sharedWorkspace ? " · Shared token workspace" : ""}{!online ? " · Offline" : ""}</small><h1>{board?.id || "Your workspaces"}</h1></div>
      {board && <span role="status">{busy ? "Working…" : `Rev ${board.revision}`}</span>}
      {buffered.length > 0 && <Button size="small" onClick={() => void run(syncBuffered)}>Offline · Sync {buffered.length} buffered</Button>}
      <Button variant="plain" onClick={onExplore}>Explore graph</Button>
    </header>
    {error && <div className="banner banner--error" role="alert">{error}</div>}
    {conflict && <div className="private-canvas__review" role="alert">{conflict} <Button variant="plain" onClick={() => setConflict("")}>Dismiss</Button></div>}
    <div className="private-canvas__toolbar">
      <label>Board <Select plain disabled={editBusy} value={board?.id || ""} onChange={(e) => { const id = e.target.value; stopRead(); setBoard(null); setTask(null); setAnswer(null); setReceipt(null); if (id) void run(async () => setBoard(await get<Board>(`/pilot/boards/${idPath(id)}`))); }}><option value="">Select a board</option>{boards.map((b) => <option key={b.id} value={b.id}>{b.id}</option>)}</Select></label>
      <label>New board <TextInput plain value={boardName} onChange={(e) => setBoardName(e.target.value)} /></label>
      <Button variant="plain" disabled={editBusy || !boardName.trim()} onClick={() => void run(async () => { const next = await post<Board>("/pilot/boards", { id: boardName.trim() }); setBoard(next); setBoardName(""); await refreshBoards(); })}>Create board</Button>
      <Button variant="plain" disabled={editBusy || !board?.can_undo} onClick={() => void run(() => operate({ type: "undo", target_operation_id: board?.undo_operation_id }))} title="Undo (Ctrl+Z)">Undo</Button>
      <Button variant="plain" disabled={editBusy || !board?.can_redo} onClick={() => void run(() => operate({ type: "redo", target_operation_id: board?.redo_operation_id }))} title="Redo (Ctrl+Shift+Z)">Redo</Button>
    </div>
    {!board && <section className="board-library">
      <h2>{boards.length ? "Open a board" : "Start with a canvas board"}</h2>
      <p>Connect knowledge bases, typed assertions, and agent proposals without changing your sources.</p>
      {boards.map((entry) => <Button variant="plain" key={entry.id} disabled={editBusy} onClick={() => void run(async () => setBoard(await get<Board>(`/pilot/boards/${idPath(entry.id)}`)))}>{entry.id} →</Button>)}
    </section>}
    {board && <div className="private-canvas__layout">
      <section className="private-canvas__main" aria-label="Canvas workspace">
        <div className="private-canvas__toolbar">
          <label>Card type <Select plain value={kind} onChange={(e) => { setKind(e.target.value as typeof kind); setOrigin(""); }}><option value="knowledge_base">Knowledge base</option><option value="composition_id">Composition</option><option value="assertion">Assertion</option></Select></label>
          {kind === "assertion" ? <>
            <label>Kind <Select plain value={assertionType} onChange={(e) => setAssertionType(e.target.value as Assertion["type"])}>{ASSERTION_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}</Select></label>
            <label>Statement <TextInput plain value={assertionText} onChange={(e) => setAssertionText(e.target.value)} placeholder="Type a claim or decision" /></label>
            <Button variant="plain" disabled={editBusy || !assertionText.trim()} onClick={() => void run(async () => { await operate({ type: "add_card", id: key(), assertion: { type: assertionType, text: assertionText.trim(), status: "draft" }, x: 80 + (board.cards.length % 4) * 200, y: 80 + (Math.floor(board.cards.length / 4) % 5) * 130 }); setAssertionText(""); })}>Add assertion</Button>
          </> : <>
            <label>Source <Select plain value={origin} onChange={(e) => setOrigin(e.target.value)}><option value="">Select</option>{(kind === "knowledge_base" ? bases : scopes.map((s) => ({ id: s.id, name: s.id }))).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</Select></label>
            <Button variant="plain" disabled={editBusy || !origin} onClick={() => void run(() => operate({ type: "add_card", id: key(), [kind]: origin, x: 80 + (board.cards.length % 4) * 200, y: 80 + (Math.floor(board.cards.length / 4) % 5) * 130 }))}>Add card</Button>
          </>}
          <Button variant="plain" onClick={() => setZoom((z) => Math.max(0.25, Math.round((z - 0.15) * 100) / 100))} aria-label="Zoom out">−</Button><span>{Math.round(zoom * 100)}%</span><Button variant="plain" onClick={() => setZoom((z) => Math.min(2.5, Math.round((z + 0.15) * 100) / 100))} aria-label="Zoom in">+</Button>
          <Button variant="plain" onClick={() => setZoom(0.45)} title="Macro semantic zoom">0.45×</Button><Button variant="plain" onClick={() => setZoom(1)} title="Standard semantic zoom">1×</Button><Button variant="plain" onClick={() => setZoom(1.35)} title="Detail semantic zoom">1.35×</Button>
          <Button variant="plain" aria-pressed={listMode} onClick={() => setListMode(!listMode)}>{listMode ? "Canvas" : "List"}</Button>
        </div>
        {pendingConnect && <div className="private-canvas__review" role="dialog" aria-label="Choose connection relation">
          <strong>Connect:</strong> {RELATIONS.map((rel) => <Button size="small" key={rel} onClick={() => void run(async () => { await operate({ type: "add_edge", id: key(), from_id: pendingConnect.fromId, to_id: pendingConnect.toId, relation: rel, label: rel }); setPendingConnect(null); })}>{rel}</Button>)} <Button variant="plain" onClick={() => setPendingConnect(null)}>Cancel</Button>
        </div>}
        <div hidden={listMode} ref={viewport} className="private-canvas__viewport" tabIndex={0} onWheel={(e) => { if (e.ctrlKey || e.metaKey) { e.preventDefault(); setZoom((z) => Math.min(2.5, Math.max(0.25, z - e.deltaY * 0.001))); } }}
          onPointerDown={(event) => { if (event.button !== 0 || (event.target as Element).closest(".private-canvas__card")) return; event.currentTarget.setPointerCapture(event.pointerId); panStart.current = { x: event.clientX, y: event.clientY, left: event.currentTarget.scrollLeft, top: event.currentTarget.scrollTop }; }}
          onPointerMove={(event) => { const p = panStart.current; if (p) { event.currentTarget.scrollLeft = p.left - (event.clientX - p.x); event.currentTarget.scrollTop = p.top - (event.clientY - p.y); } }}
          onPointerUp={() => { panStart.current = null; }}>
          <div className="private-canvas__world" style={{ width: 1200 * zoom, height: 800 * zoom }}>
            <div className="private-canvas__plane" style={{ transform: `scale(${zoom})` }}>
              {!board.cards.length && <div className="canvas-hint">Add a knowledge base or assertion, then drag from ● to connect cards.</div>}
              <svg className="private-canvas__edges" width="1200" height="800" aria-hidden="true">
                {board.edges.map((edge) => { const a = cardsById.get(edge.from_id); const b = cardsById.get(edge.to_id); if (!a || !b) return null; const p = position(a); const q = position(b); return <g key={edge.id}><line x1={p.x + 80} y1={p.y + 35} x2={q.x + 80} y2={q.y + 35} />{zoomTier !== "macro" && <text x={(p.x + q.x) / 2 + 80} y={(p.y + q.y) / 2 + 25}>{edge.relation || edge.label}</text>}</g>; })}
                {connectWire && <path d={`M ${connectWire.x1} ${connectWire.y1} C ${connectWire.x1 + 60} ${connectWire.y1}, ${connectWire.x2 - 60} ${connectWire.y2}, ${connectWire.x2} ${connectWire.y2}`} fill="none" stroke="var(--accent)" strokeWidth="2.5" strokeDasharray="5 4" />}
              </svg>
              {board.cards.map((card) => { const p = position(card); const cKind = card.assertion ? "assertion" : card.evidence ? "evidence" : card.composition_id ? "composition" : "base"; return <div className={`private-canvas__card is-${zoomTier}${board.selected.includes(card.id) ? " is-selected" : ""}`} data-card-id={card.id} key={card.id} style={{ left: p.x, top: p.y }}>
                <Button variant="plain" className="private-canvas__handle" onPointerDown={(e) => beginDrag(e, card)} onPointerMove={moveDrag} onPointerUp={endDrag} aria-label={`Move ${displayName(card)}`}>⋮⋮</Button>
                <Button variant="plain" className="private-canvas__select" data-kind={cKind} aria-pressed={board.selected.includes(card.id)} disabled={editBusy} onClick={() => toggleCard(card.id)}>
                  {zoomTier !== "macro" && <small>{card.assertion ? `${card.assertion.type} · ${card.assertion.status}` : card.evidence ? "Task evidence" : card.composition_id ? "Composition" : "Knowledge base"}</small>}
                  <strong>{displayName(card)}</strong>
                  {zoomTier === "detail" && card.assertion?.text && <span className="canvas-detail-excerpt">{card.assertion.text}</span>}
                  {zoomTier === "detail" && card.evidence && <span className="canvas-detail-excerpt">{card.evidence.source} · {card.evidence.sha256.slice(0, 8)}</span>}
                </Button>
                {zoomTier !== "macro" && <Button variant="plain" className="private-canvas__port" aria-label={`Connect from ${displayName(card)}`} title="Drag to another card to connect" onPointerDown={(e) => beginConnect(e, card)} onPointerMove={moveConnect} onPointerUp={endConnect}>●</Button>}
              </div>; })}
            </div>
          </div>
        </div>
        <details open={listMode} onToggle={(e) => setListMode(e.currentTarget.open)}><summary>Card list and keyboard controls</summary>{board.cards.map((card) => <div className="private-canvas__list-row" key={card.id}><Button variant="plain" disabled={editBusy} onClick={() => toggleCard(card.id)}>{displayName(card)}</Button><Button variant="plain" disabled={editBusy} onClick={() => void run(() => operate({ type: "remove_card", id: card.id }))}>Remove</Button></div>)}</details>
      </section>
      <aside className={`private-canvas__side sheet-${sheetState}`} aria-label="Inspector">
        <div className="sheet-grabber" role="group" aria-label="Inspector height">{(["peek", "half", "full"] as const).map((s) => <Button variant="plain" key={s} aria-pressed={sheetState === s} onClick={() => setSheetState(s)}>{s}</Button>)}</div>
        <div className="inspector-tabs">{["Selection", "Ask", "Proposals", "Scopes"].map((name) => <Button variant="plain" key={name} aria-pressed={panel === name} onClick={() => setPanel(name)}>{name}{name === "Proposals" && proposals.length ? ` (${proposals.length})` : ""}</Button>)}</div>
        <div hidden={panel !== "Selection"}>
          <h2>{selected.length} selected</h2>
          {selected.map((card) => <Button variant="plain" className="selection-card" key={card.id} onClick={() => toggleCard(card.id)}>{displayName(card)} ×</Button>)}
          <details><summary>Connect cards</summary>
            <label>From <Select plain value={from} onChange={(e) => setFrom(e.target.value)}><option value="">Select</option>{board.cards.map((c) => <option key={c.id} value={c.id}>{title(c)}</option>)}</Select></label>
            <label>To <Select plain value={to} onChange={(e) => setTo(e.target.value)}><option value="">Select</option>{board.cards.map((c) => <option key={c.id} value={c.id}>{title(c)}</option>)}</Select></label>
            <label>Relation <Select plain value={edgeRelation} onChange={(e) => setEdgeRelation(e.target.value as EdgeRelation)}>{RELATIONS.map((r) => <option key={r} value={r}>{r}</option>)}</Select></label>
            <label>Reason <TextInput plain value={reason} onChange={(e) => setReason(e.target.value)} /></label>
            <Button variant="plain" disabled={editBusy || !from || !to || from === to} onClick={() => void run(async () => { await operate({ type: "add_edge", id: key(), from_id: from, to_id: to, relation: edgeRelation, label: reason.trim() || edgeRelation }); setReason(""); })}>Connect</Button>
          </details>
        </div>
        <div hidden={panel !== "Proposals"}>
          <h2>Agent proposals</h2>
          {!proposals.length && <p className="muted small">No pending agent proposals.</p>}
          {proposals.map((p) => <div key={p.proposal_id} className="private-canvas__review"><strong>{p.proposer}</strong>: {p.summary} <small>({p.actions.length} change(s))</small><div><Button variant="primary" size="small" onClick={() => void run(async () => { const res = await post<{ board: Board }>(`${boardPath}/proposals/${idPath(p.proposal_id)}/accept`, {}); setBoard(res.board); await refreshProposals(board.id); })}>Accept</Button> <Button size="small" onClick={() => void run(async () => { await post(`${boardPath}/proposals/${idPath(p.proposal_id)}/dismiss`, {}); await refreshProposals(board.id); })}>Dismiss</Button></div></div>)}
          <Button size="small" onClick={() => void run(() => refreshProposals(board.id))}>Refresh proposals</Button>
        </div>
        <div hidden={panel !== "Scopes"}>
          <details><summary>Build scope from selected KBs</summary><label>Name <TextInput plain value={scopeName} onChange={(e) => setScopeName(e.target.value)} /></label><Button variant="plain" disabled={!scopeName.trim() || selectedBases.length < 2} onClick={() => void run(async () => setScopePreview(await post<ScopePreview>("/scope-plans/union", { id: scopeName.trim(), origins: selectedBases, expected: 0, idempotency_key: key() })))}>Preview scope</Button>{scopePreview && <Button variant="plain" onClick={() => void run(async () => { await post(`/scope-plans/${idPath(scopePreview.plan_id)}/apply`, { ...scopePreview.apply_body, preview_token: scopePreview.token }); setScopePreview(null); await refreshChoices(); })}>Save scope</Button>}</details>
          <PrivateCompositions />
        </div>
        <section hidden={panel !== "Ask"} className="task-inspector">
          <h2>Scoped task</h2>
          {!taskActive && <Button variant="plain" disabled={editBusy || (!selectedBases.length && !selectedCompositionIds.length)} onClick={() => void run(async () => { acceptTask(await post<Task>("/pilot/tasks", { id: key(), knowledge_bases: selectedBases, composition_ids: selectedCompositionIds, ttl_seconds: 120 })); setTaskInputs({ bases: selectedBases, compositions: selectedCompositionIds }); setAnswer(null); setReceipt(null); setPromotion(null); })} className="canvas-primary">Start 2-minute task</Button>}
          {task && taskActive && <>
            <div className="task-actions"><strong>{remaining ?? 0}s left</strong><Button variant="plain" onClick={() => void run(async () => acceptTask(await post<Task>(`${taskPath}/extend`, { expected_generation: task.generation, ttl_seconds: 120 })))}>Extend</Button><Button variant="plain" onClick={() => void run(async () => acceptTask(await post<Task>(`${taskPath}/end`, { expected_generation: task.generation })))}>End</Button></div>
            <label>Search or ask <TextArea plain value={query} onChange={(e) => setQuery(e.target.value)} /></label>
            <div className="task-actions">
              <Button variant="plain" disabled={readPending || !query.trim()} onClick={() => void readTask("search")}>Search</Button>
              <Button variant="plain" disabled={readPending || !query.trim()} onClick={() => void readTask("ask")}>Ask</Button>
              {readPending && <Button variant="danger" onClick={stopRead}>Stop</Button>}
            </div>
            <details><summary>Save task scope as composition</summary><label>Name <TextInput plain value={promotionName} onChange={(e) => setPromotionName(e.target.value)} /></label><Button variant="plain" disabled={!promotionName.trim()} onClick={() => void run(async () => setPromotion(await post<Promotion>(`${taskPath}/promotion-preview`, { expected_generation: task.generation, promotion_id: key(), target_id: promotionName.trim() })))}>Review</Button>{promotion && <Button variant="plain" onClick={() => void run(async () => { const applied = await post<{ operation_id: string }>(`${taskPath}/promotion-apply`, { expected_generation: task.generation, promotion_id: promotion.promotion_id, preview_token: promotion.preview_token }); setPromotionOperation(applied.operation_id); setPromotion(null); await refreshChoices(); })}>Save</Button>}</details>
            {answer && <div className="scope-results">{answer.answer && <p>{answer.answer}</p>}{(answer.results || answer.citations || []).map((p, i) => <div key={i}><strong>{p.origin}</strong> {p.source || p.source_id} / {p.path}<p>{p.snippet || p.text}</p></div>)}</div>}
            <EvidenceHistory key={`${task.id}:${task.generation}`} task={{ id: task.id, generation: task.generation }} />
          </>}
        </section>
        {promotionOperation && <Button variant="plain" onClick={() => void run(async () => { await post(`/scope-operations/${idPath(promotionOperation)}/undo`, { idempotency_key: key() }); setPromotionOperation(""); await refreshChoices(); })}>Undo saved scope</Button>}
      </aside>
    </div>}
  </div>;
}
