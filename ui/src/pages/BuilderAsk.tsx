import { useState } from "react";
import { Button, Checkbox, Select, TextInput } from "../components/form";
import { request } from "../api/client";
import { identity, type Member } from "./builderTree";

export type Tag = {uid:string; name:string; kind:"drawn"|"manual"|"deep"|"shallow"|"parent"; query:string; scope:string};
export type Group = Tag & { members:Member[] };
export const exact = ({origin,id,source,path}:Member) => ({origin,id,source,path});
export function recoverGroups(files:(Member & {groups?:Tag[]})[]) {
  const groups = new Map<string,Group>();
  for (const file of files) for (const tag of file.groups || []) {
    if (!groups.has(tag.uid)) groups.set(tag.uid,{...tag,members:[]});
    groups.get(tag.uid)!.members.push(file);
  }
  return [...groups.values()];
}
type Hit = Member & {snippet?:string};
type Props = {
  bases:{id:string;name:string}[]; focus:{name:string;files:Member[]}|null; files:Member[];
  close:()=>void; create:(group:Group)=>void; inspect:(file:Member)=>void; initialQuestion?:string; initialScope?:"all"|"focus"|"draft"|"bases";
};
export function BuilderAsk({bases,focus,files,close,create,inspect,initialQuestion="",initialScope="all"}:Props) {
  const [scope,setScope] = useState<"all"|"focus"|"draft"|"bases">(initialScope);
  const [selected,setSelected] = useState<string[]>([]);
  const [query,setQuery] = useState(initialQuestion);
  const [depth,setDepth] = useState<"shallow"|"deep">("shallow");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [title,setTitle] = useState("");
  const [result,setResult] = useState<{hits:Hit[]; tag:Tag}|null>(null);
  const [picked,setPicked] = useState(new Set<string>());
  const subset = scope==="focus" ? focus?.files || [] : scope==="draft" ? files : [];
  const ids = scope==="all" ? bases.map(k=>k.id) : scope==="bases" ? selected : [...new Set(subset.map(f=>f.origin))];
  async function search() {
    if (!ids.length || !query.trim() || busy) return;
    setBusy(true); setError(""); setResult(null);
    const context = scope==="all" ? "All accessible KBs" : scope==="focus" ? focus!.name : scope==="draft" ? "Linked files" : ids.join(", ");
    try {
      const data = await request<{results:Hit[]}>("/builder/concepts",{method:"POST",headers:{"x-pheasant-knowledge-base":""},
        body:JSON.stringify({query:query.trim(),depth,knowledge_bases:ids,files:subset.map(exact),limit:50})});
      const hits = [...new Map(data.results.map(hit=>[identity(hit),hit])).values()];
      setResult({hits,tag:{uid:crypto.randomUUID(),kind:depth,scope:context,query:query.trim(),name:query.trim()}});
      setTitle(query.trim().slice(0,128)); setPicked(new Set(hits.map(identity)));
    } catch(e) { setError(e instanceof Error ? e.message : "Search unavailable"); }
    finally { setBusy(false); }
  }
  return <section className="builder-ask" aria-label="Ask the catalog">
    <div className="builder-actions"><h2>Ask the catalog</h2><Button onClick={close}>Close</Button></div>
    <form onSubmit={e=>{e.preventDefault();void search();}}>
      {initialScope==="focus" && scope==="focus" && <small className="builder-scope-chip">Exact evidence file · {focus?.files[0]?.origin} / {focus?.files[0]?.source} / {focus?.files[0]?.path}</small>}
      <TextInput plain aria-label="Concept" autoFocus maxLength={256} placeholder="Find a concept or phrase" value={query} onChange={e=>setQuery(e.target.value)}/>
      <Select plain aria-label="Search depth" value={depth} onChange={e=>setDepth(e.target.value==="deep"?"deep":"shallow")}>
        <option value="shallow">Shallow · metadata</option><option value="deep">Deep · indexed text</option>
      </Select>
      <Select plain aria-label="Search scope" value={scope} onChange={e=>setScope(e.target.value as "all"|"bases"|"focus"|"draft")}>
        <option value="all">All accessible KBs</option><option value="bases">Choose KBs</option>
        <option value="focus" disabled={!focus?.files.length}>Selection · {focus?.name || "none"}</option>
        <option value="draft" disabled={!files.length}>Linked files ({files.length})</option>
      </Select>
      <Button variant="plain" className="builder-primary" disabled={!ids.length || !query.trim() || busy}>{busy?"Searching…":"Find files"}</Button>
    </form>
    {scope==="bases" && <div className="builder-actions">{bases.map(k=><label key={k.id}><Checkbox checked={selected.includes(k.id)}
      onChange={e=>setSelected(e.target.checked?[...selected,k.id]:selected.filter(id=>id!==k.id))}/>{k.name}</label>)}</div>}
    {error && <p role="alert">{error}</p>}
    {result && <><small>{result.tag.kind} · {result.tag.query} · {result.tag.scope} · {result.hits.length} matches{result.hits.length===50?" (first 50)":""}</small>
      {!!result.hits.length && <><div className="builder-actions"><label><Checkbox checked={picked.size===result.hits.length}
        onChange={e=>setPicked(new Set(e.target.checked?result.hits.map(identity):[]))}/> Select all</label>
        <TextInput plain aria-label="Group name" maxLength={128} value={title} onChange={e=>setTitle(e.target.value)}/>
        <Button disabled={!picked.size || !title.trim()} onClick={()=>create({...result.tag,name:title.trim(),members:result.hits.filter(f=>picked.has(identity(f)))})}>Add group ({picked.size})</Button></div>
        {result.hits.map(hit=><div className="builder-match" key={identity(hit)}><Checkbox aria-label={"Select "+hit.path} checked={picked.has(identity(hit))}
          onChange={()=>setPicked(prev=>{const next=new Set(prev);if(!next.delete(identity(hit)))next.add(identity(hit));return next;})}/>
          <Button variant="plain" onClick={()=>inspect(hit)}>{hit.path}<small>{hit.origin} / {hit.source} {hit.snippet}</small></Button></div>)}</>}
    </>}
  </section>;
}
