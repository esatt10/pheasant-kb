import { useEffect, useRef, useState } from "react";
import { ApiError, request } from "../api/client";
import { filterBuilderQuestions } from "./builderQuestionFilter";

type Question = { id: string; question: string; minimal_answer?: string; section?: string; origin: string; artifact_id: string; source: string; path: string; revision?: number; source_digest?: string; evidence?: { chunk_id?: string; locator?: {kind?:string;unit?:string;start?:number;end?:number}; excerpt?:string; span_digest?: string }[] };
type Page = { questions: Question[]; next_cursor?: string | null; total?: number; status_counts?: Record<string, number>; topic_groups?:{label:string;count:number;row_kind:string}[] };

/** Questions are always requested against the exact draft or node expression. */
type QuestionScope = { expression?: Record<string, unknown>; composition_id?: string; target?: Record<string, unknown> };

export function QuestionChip({scope,open,className=""}:{scope:QuestionScope;open:()=>void;className?:string}) {
  const [hover,setHover] = useState(false);
  const [focused,setFocused] = useState(false);
  const [preview,setPreview] = useState<string[]>([]);
  const visible = hover || focused;
  const key = JSON.stringify(scope);
  useEffect(()=>{
    setPreview([]);
    if(!visible)return;
    const controller = new AbortController();
    const timer = window.setTimeout(()=>{
      request<Page>("/builder/questions", {
        method:"POST",signal:controller.signal,
        headers:{"content-type":"application/json","x-pheasant-knowledge-base":""},
        body:JSON.stringify({...scope,limit:3})
      }).then(page=>{
        if(!controller.signal.aborted)setPreview(page.questions.map(row=>row.question));
      }).catch(()=>{ /* Opening the inspector exposes any current error. */ });
    },focused ? 0 : 350);
    return ()=>{controller.abort();window.clearTimeout(timer);};
  },[visible,key,focused]);
  return <button type="button" className={"builder-question-open btn "+className}
    onMouseEnter={()=>setHover(true)} onMouseLeave={()=>setHover(false)}
    onFocus={()=>setFocused(true)} onBlur={()=>setFocused(false)}
    onKeyDown={e=>{if(e.key==="Escape"){setHover(false);setFocused(false);}}}
    onClick={open}>What can this answer?
    {visible && preview.length>0 && <span className="builder-starters" role="tooltip">
      {preview.map((label,i)=><span key={i}>{label}</span>)}
    </span>}
  </button>;
}
export function BuilderQuestions({ scope, draftScope, selectionScope, onAsk, onOpenFile, close }: { scope: QuestionScope; draftScope: QuestionScope; selectionScope: QuestionScope | null; onAsk: (question: Question) => void; onOpenFile: (question: Question) => void; close: () => void }) {
  const [filter, setFilter] = useState("");
  const [rows, setRows] = useState<Question[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [previousCursors, setPreviousCursors] = useState<string[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);
  const [statusCounts, setStatusCounts] = useState<Record<string, number>>({});
  const [topicGroups,setTopicGroups] = useState<{label:string;count:number;row_kind:string}[]>([]);
  const [verified, setVerified] = useState<Record<string, Question>>({});
  const [evidenceError, setEvidenceError] = useState("");
  const evidenceEpoch = useRef(0);
  const evidenceController = useRef<AbortController|null>(null);
  const [scopeChoice, setScopeChoice] = useState<"selection"|"draft">(() => selectionScope && JSON.stringify(scope) === JSON.stringify(selectionScope) ? "selection" : "draft");
  const activeScope = scopeChoice === "selection" && selectionScope ? selectionScope : draftScope;
  const key = JSON.stringify(activeScope);
  useEffect(() => { evidenceEpoch.current++; evidenceController.current?.abort(); setRows([]); setCursor(null); setPreviousCursors([]); setNext(null); setError(""); setExpanded(null); setStatusCounts({}); setTopicGroups([]); setVerified({}); setEvidenceError(""); }, [key, filter]);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setBusy(true); setError("");
    const timer = window.setTimeout(() => {
      request<Page>("/builder/questions", { method: "POST", signal: controller.signal, headers: { "content-type": "application/json", "x-pheasant-knowledge-base": "" }, body: JSON.stringify({ ...activeScope, query: filter.trim() || undefined, limit: 25, cursor: cursor || undefined }) })
        .then(page => { if (active) { setRows(page.questions); setNext(page.next_cursor || null); setStatusCounts(page.status_counts || {}); setTopicGroups(page.topic_groups || []); } })
        .catch(e => { if (!active || controller.signal.aborted) return; if (e instanceof ApiError && e.status === 409 && cursor) { setRows([]); setCursor(null); setPreviousCursors([]); setNext(null); setError("The question list changed. Reloading from the first page."); return; } setRows([]); setNext(null); setPreviousCursors([]); setStatusCounts({}); setTopicGroups([]); setError(e instanceof Error ? e.message : "Could not load questions."); })
        .finally(() => { if (active) setBusy(false); });
    }, filter ? 250 : 0);
    return () => { active = false; controller.abort(); window.clearTimeout(timer); };
  }, [key, filter, cursor]);
  const shown = filterBuilderQuestions(rows, filter);
  async function expand(q: Question) {
    if(expanded===q.id){evidenceEpoch.current++;evidenceController.current?.abort();setExpanded(null);return;}
    const epoch=++evidenceEpoch.current;
    evidenceController.current?.abort();
    const controller=new AbortController();evidenceController.current=controller;
    setExpanded(q.id);setEvidenceError("");setVerified(old=>{const next={...old};delete next[q.id];return next;});
    try {
      const fresh=await request<Question>("/builder/question-companions/inspect",{method:"POST",signal:controller.signal,headers:{"content-type":"application/json","x-pheasant-knowledge-base":""},body:JSON.stringify({question_id:q.id,...activeScope})});
      if(epoch===evidenceEpoch.current)setVerified(old=>({...old,[q.id]:fresh}));
    } catch(e) { if(epoch===evidenceEpoch.current&&!controller.signal.aborted){setVerified(old=>{const next={...old};delete next[q.id];return next;});setEvidenceError(e instanceof Error?e.message:"Evidence is no longer authorized.");} }
  }
  return <section className="builder-questions" aria-label="Questions this selection can answer">
    <header><h2>What can this answer?</h2><button className="btn" onClick={close}>Back</button></header>
    <div className="builder-question-scopes" role="group" aria-label="Question scope">
      <button className="btn" aria-pressed={scopeChoice==="selection"} disabled={!selectionScope} onClick={()=>{setScopeChoice("selection");setCursor(null);setPreviousCursors([]);}}>This node</button>
      <button className="btn" aria-pressed={scopeChoice==="draft"} onClick={()=>{setScopeChoice("draft");setCursor(null);setPreviousCursors([]);}}>In this draft</button>
    </div>
    <label className="builder-question-filter">Filter questions<input autoFocus value={filter} onChange={e => setFilter(e.target.value)} placeholder="Find a question" /></label>
    {error && <p role="alert">{error}</p>}{busy && !rows.length && <p role="status">Loading questions…</p>}
    {evidenceError && <p role="alert">{evidenceError}</p>}
    {Object.keys(statusCounts).length > 0 && <div className="builder-question-status" aria-label="Question status counts">{Object.entries(statusCounts).map(([status,count])=><span key={status}>{status}: {count}</span>)}</div>}
    {!!topicGroups.length && <details className="builder-topic-groups"><summary>Sections and topics ({topicGroups.length})</summary><ul>{topicGroups.map(group=><li key={group.label}>{group.label} · {group.count}</li>)}</ul></details>}
    {!busy && !error && shown.length === 0 && <p>{filter ? "No questions match this filter." :
      statusCounts.pending ? "Questions pending" : statusCounts.failed ? "Question processing failed." :
      statusCounts.budget_deferred ? "More questions deferred by budget." :
      statusCounts.unsupported ? "No supported passages available." : "No supported questions in this scope."}</p>}
    <div className="builder-question-list">{shown.map(q => <article key={q.id}>
      <button className="builder-question-chip" title={q.question} onClick={() => onAsk(q)}>{q.question}</button>
      {q.minimal_answer && <p>{q.minimal_answer}</p>}
      <small>{q.origin} · {q.source} / {q.path}{q.section ? ` · ${q.section}` : ""}{q.revision != null ? ` · revision ${q.revision}` : ""}</small>
      {!!q.evidence?.length && <><button className="btn" aria-expanded={expanded === q.id} onClick={() => void expand(q)}>Evidence ({q.evidence.length})</button>{expanded === q.id && (!verified[q.id] ? <p role="status">Rechecking evidence access…</p> : <><small>Authorized revision {verified[q.id]!.revision ?? "current"}{verified[q.id]!.source_digest?.slice(0,12) ? " · "+verified[q.id]!.source_digest?.slice(0,12) : ""}</small><ul>{verified[q.id]!.evidence?.map((e,i)=><li key={e.chunk_id || i}>{e.excerpt && <blockquote>{e.excerpt}</blockquote>}<small>{e.locator?.kind === "text_span" ? `Text · bytes ${e.locator.start}–${e.locator.end}` : e.chunk_id || "Source passage"}{e.span_digest ? ` · ${e.span_digest.slice(0,12)}` : ""}</small><button className="btn" onClick={()=>onOpenFile(verified[q.id]!)}>Open evidence file</button></li>)}</ul></>)}</>}
      <button className="btn" onClick={() => onAsk(q)}>Ask this</button>
    </article>)}</div>
    <div className="builder-question-pages">
      <button className="btn" disabled={busy || previousCursors.length === 0} onClick={() => { const prior=[...previousCursors]; const page=prior.pop() ?? null; setRows([]); setPreviousCursors(prior); setCursor(page); }}>Previous</button>
      {next && <button className="btn" disabled={busy} onClick={() => { setRows([]); setPreviousCursors(old=>[...old,cursor ?? ""]); setCursor(next); }}>Next</button>}
    </div>
  </section>;
}
