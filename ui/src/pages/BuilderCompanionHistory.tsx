import { useEffect, useRef, useState } from "react";
import { request } from "../api/client";

type History = { revision:number; history:{lineage_id:string;question_id?:string;event_type:string;source_revision?:number;answer_revision?:number;evidence_revision?:number;label_revision?:number;policy_version?:string;observed_at:string}[] };
type Job = { id:string;status:string;action:string;created_at?:string;updated_at?:string;targets?:{artifact_id:string;revision:number}[] };

export function BuilderCompanionHistory({artifactId,origin,scope}:{artifactId:string;origin:string;scope:{expression?:Record<string,unknown>;composition_id?:string}}) {
  const [history,setHistory]=useState<History|null>(null);
  const [historyRefresh,setHistoryRefresh]=useState(0);
  const [job,setJob]=useState<Job|null>(null);
  const [jobs,setJobs]=useState<Job[]>([]);
  const [error,setError]=useState("");
  const scopeKey=JSON.stringify(scope);
  const scopeCurrent=useRef(scopeKey);
  scopeCurrent.current=scopeKey;
  const headers={"x-pheasant-knowledge-base":origin};
  useEffect(()=>{setHistory(null);setJob(null);setJobs([]);setError("");},[artifactId,origin,scopeKey]);
  useEffect(()=>{
    const controller=new AbortController();
    setHistory(null);
    request<History>(`/documents/${encodeURIComponent(artifactId)}/question-companions/history`,{headers,signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted)setHistory(value);}).catch(e=>{if(!controller.signal.aborted)setError(e instanceof Error?e.message:"History is unavailable.");});
    return ()=>controller.abort();
  },[artifactId,origin,historyRefresh,scopeKey]);
  useEffect(()=>{
    if(!job || !["queued","pending","running","accepted"].includes(job.status.toLowerCase()))return;
    const controller=new AbortController();
    const timer=window.setTimeout(()=>request<Job>(`/question-companion-jobs/${encodeURIComponent(job.id)}`,{headers,signal:controller.signal})
      .then(next=>{if(controller.signal.aborted)return;setJob(next);if(["succeeded","failed","stale","unsupported","canceled"].includes(next.status)){setHistoryRefresh(value=>value+1);void refreshJobs();}})
      .catch(e=>{if(!controller.signal.aborted)setError(e instanceof Error?e.message:"Job status is unavailable.");}),1200);
    return ()=>{controller.abort();window.clearTimeout(timer);};
  },[job,origin,artifactId,scopeKey]);
  async function start(action:"retry"|"request_more") {
    const requestScope=scopeKey;
    setError("");
    try { const result=await request<Job>("/question-companion-jobs",{method:"POST",headers:{...headers,"content-type":"application/json"},body:JSON.stringify({artifact_ids:[artifactId],action,idempotency_key:crypto.randomUUID(),...scope})});if(scopeCurrent.current===requestScope){setJob(result);void refreshJobs();} }
    catch(e){if(scopeCurrent.current===requestScope)setError(e instanceof Error?e.message:"Could not start companion job.");}
  }
  async function refreshJobs() {
    const requestScope=scopeKey;
    try { const result=await request<{jobs:Job[]}>("/question-companion-jobs",{headers});if(scopeCurrent.current===requestScope)setJobs(result.jobs||[]); }
    catch(e){if(scopeCurrent.current===requestScope)setError(e instanceof Error?e.message:"Jobs are unavailable.");}
  }
  async function cancel(id:string) {
    const requestScope=scopeKey;
    try { const result=await request<Job>("/question-companion-jobs/"+encodeURIComponent(id)+"/cancel",{method:"POST",headers});if(scopeCurrent.current===requestScope){setJobs(old=>old.map(item=>item.id===id?result:item));if(job?.id===id)setJob(result);} }
    catch(e){if(scopeCurrent.current===requestScope)setError(e instanceof Error?e.message:"Could not cancel this job.");}
  }
  return <details className="builder-companion-history"><summary>Question history and jobs</summary>
    <div className="builder-actions"><button className="btn" onClick={()=>void start("retry")}>Retry questions</button><button className="btn" onClick={()=>void start("request_more")}>Request more</button><button className="btn" onClick={()=>void refreshJobs()}>Refresh jobs</button></div>
    {job&&<p role="status">{job.action} · {job.status} · job {job.id}</p>}{error&&<p role="alert">{error}</p>}
    {jobs.map(item=><article key={item.id}><strong>{item.action} · {item.status}</strong><small>{item.id} · {(item.targets||[]).length} target(s)</small>
      {["queued","running"].includes(item.status)&&<button className="btn" onClick={()=>void cancel(item.id)}>Cancel job</button>}</article>)}
    {!history&&<p className="muted small">Loading history…</p>}
    {history&&<><small>Current revision {history.revision}</small>{history.history.length?history.history.map((item,i)=><article key={item.lineage_id+":"+i}>
      <strong>{item.event_type}</strong><small>{item.observed_at} · source r{item.source_revision ?? "?"} · answer r{item.answer_revision ?? "?"} · evidence r{item.evidence_revision ?? "?"} · policy {item.policy_version ?? "?"}</small>
    </article>):<p>No question history for this file.</p>}</>}
  </details>;
}
