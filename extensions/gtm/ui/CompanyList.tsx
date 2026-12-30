import { SkeletonRows } from "@pheasant/ui/components/Skeleton";
import { itemMark, useOpenItem, useSelectedItems } from "@pheasant/ui/agent/OpenItem";
import { localName } from "@pheasant/ui/agent/workspaceModel";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { gtmApi } from "./api";
import { classificationTitle, fieldValueText } from "./GtmAccountBrief";
import type { GtmCatalogCompanyStatus as Status, GtmCompanyRow as Row, GtmCatalogQuery } from "./types";
import { Button, Checkbox, TextInput } from "@pheasant/ui/components/form";

export const companyName = (id:string) => id.replace(/[-_]/g," ").replace(/\b\w/g,c=>c.toUpperCase());
export const needsReview = (s:Status) => s.status==="failed" || s.description?.status==="too_little_evidence" || s.description?.confidence==="low" || !!s.superseded_fields?.length;
function avatar(name:string) {
  const initials=name.split(/\s+/).slice(0,2).map(x=>x[0]).join("").toUpperCase();
  return <span aria-hidden="true" className={"crm-avatar tone-"+(name.charCodeAt(0)+name.length)%6}>{initials}</span>;
}
function segmentLabel(value?:string|null) {
  if(!value)return "—";
  return value.length<=4?value.toUpperCase():companyName(value);
}
function exportRows(rows:Row[]){
  const quote=(value:string)=>'"'+(/^[\s]*[=+@-]/.test(value)?"'":"")+value.replaceAll('"','""')+'"';
  const csv=[["Company","Domain","Segment","Industry","Sub-industry","NAICS"],...rows.map(r=>[r.company,r.domain,r.segment??"",r.classification?.industry??"",r.classification?.sub_industry??"",r.classification?.code??""])]
    .map(row=>row.map(v=>quote(v||"")).join(",")).join("\r\n");
  const url=URL.createObjectURL(new Blob(["\uFEFF",csv],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");a.href=url;a.download="companies.csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
type Sort = "company"|"industry"|"segment"|"domain";
type Props = {source:string; rows:Row[]; standing:Status[]; criteria:GtmCatalogQuery; change:(value:GtmCatalogQuery)=>void;
  link:(id:string)=>string; loading:boolean;more:boolean;openFilters:()=>void; filterCount:number;clear:()=>void};
export function CompanyList({source,rows,standing,criteria,change,link,loading,more,openFilters,filterCount,clear}:Props){
  const [search,setSearch]=useState(criteria.search??"");
  const [selection,setSelection]=useState<string[]>([]);
  const [preview,setPreview]=useState("");
  const [columns,setColumns]=useState(["segment","industry","status","checked"]);
  const [choose,setChoose]=useState(false);
  const offset=criteria.offset??0,limit=criteria.limit??25;
  useEffect(()=>{
    if((criteria.search??"")===search.trim())return;
    const t=setTimeout(()=>change({...criteria,offset:0,search:search.trim()||undefined}),250);
    return ()=>clearTimeout(t);
  },[search,criteria]);
  useEffect(()=>{setSelection([]);setPreview("");},[criteria]);
  useEffect(()=>{
    const close=(e:KeyboardEvent)=>{if(e.key==="Escape"){setPreview("");setChoose(false);}};
    window.addEventListener("keydown",close);return ()=>window.removeEventListener("keydown",close);
  },[]);
  const profile=useQuery({queryKey:["gtm-catalog",source,"company",preview],enabled:!!preview,queryFn:()=>gtmApi.readGtmCompany(source,preview)});
  const data=profile.data;
  const selected=rows.filter(r=>selection.includes(r.company_id));
  const all=rows.length>0&&selected.length===rows.length;
  const catalog=localName(source);
  useSelectedItems("company",selected.map(r=>({id:`${catalog}/${r.company_id}`,name:r.company})));
  useOpenItem("company",preview?`${catalog}/${preview}`:null);
  const sort=(key:Sort)=>change({...criteria,sort:key,descending:criteria.sort===key&&!criteria.descending,offset:0});
  const heading=(key:Sort,label:string)=><th scope="col" aria-sort={criteria.sort===key?(criteria.descending?"descending":"ascending"):"none"}>
    <Button variant="plain" onClick={()=>sort(key)}>{label} <span>{criteria.sort===key?(criteria.descending?"↓":"↑"):"↕"}</span></Button></th>;
  const enabled=(key:string)=>columns.includes(key);
  const choices=[["segment","Segment"],["industry","Industry"],["domain","Domain"],["status","Research"],["checked","Last checked"]];
  return <div className="crm-list">
    <div className="crm-toolbar">
      <label className="crm-search"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="10" cy="10" r="7"/><path d="M15 15l6 6"/></svg>
        <TextInput plain type="search" aria-label="Search companies" placeholder="Search by company or domain" value={search} onChange={e=>setSearch(e.target.value)}/></label>
      <Button onClick={openFilters}><svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="M2 5h4m4 0h8M2 14h8m4 0h4"/><circle cx="8" cy="5" r="2"/><circle cx="12" cy="14" r="2"/></svg>Filters{filterCount?" ("+filterCount+")":""}</Button>
      {filterCount>0&&<Button variant="plain" className="crm-link" onClick={()=>{setSearch("");clear();}}>Clear filters</Button>}
      <span className="crm-spacer"/>
      <div className="crm-choose"><Button aria-expanded={choose} onClick={()=>setChoose(!choose)}>Columns ⌄</Button>
        {choose&&<div className="crm-column-menu">{choices.map(([id,label])=><Checkbox key={id} label={label} checked={enabled(id)} onChange={()=>setColumns(enabled(id)?columns.filter(k=>k!==id):[...columns,id])}/>)}
        <Button onClick={()=>setChoose(false)}>Done</Button></div>}</div>
      <Button disabled={!rows.length} onClick={()=>exportRows(selected.length?selected:rows)}>{selected.length?"Export selected ("+selected.length+")":"Export page"}</Button>
    </div>
    <div className="crm-table-wrap">
      <table className="crm-table"><thead><tr><th><Checkbox aria-label="Select page" checked={all} disabled={!rows.length} onChange={()=>setSelection(all?[]:rows.map(r=>r.company_id))}/></th>
      {heading("company","Company")}{enabled("segment")&&heading("segment","Segment")}{enabled("industry")&&heading("industry","Industry")}
      {enabled("domain")&&heading("domain","Domain")}{enabled("status")&&<th>Research</th>}{enabled("checked")&&<th>Last checked</th>}<th aria-label="Preview"/></tr></thead>
      <tbody>{rows.map(r=>{
        const id=r.company_id,s=standing.find(x=>x.company_id===id);
        const checked=selection.includes(id);
        const label=s&&needsReview(s)?"Review":s?.status==="collecting"||s?.refresh_requested?"Updating":"Indexed";
        return <tr key={id} {...itemMark("company",`${catalog}/${id}`)} className={checked||preview===id?"is-selected":""}>
          <td><Checkbox checked={checked} aria-label={"Select "+r.company} onChange={()=>setSelection(checked?selection.filter(x=>x!==id):[...selection,id])}/></td>
          <td><Link className="crm-identity" to={link(id)}>{avatar(r.company)}<span><strong>{r.company}</strong>{!enabled("domain")&&<small>{r.domain}</small>}</span></Link></td>
          {enabled("segment")&&<td><span className="crm-tag">{segmentLabel(r.segment)}</span></td>}
          {enabled("industry")&&<td title={r.classification?classificationTitle(r.classification):undefined}>{r.classification?.sub_industry||r.classification?.industry||"Unclassified"}<small>{r.classification?.code&&"NAICS "+r.classification.code}</small></td>}
          {enabled("domain")&&<td>{r.domain}</td>}
          {enabled("status")&&<td><span className={"crm-state state-"+label}>{label}</span></td>}
          {enabled("checked")&&<td>{s?.checked_at?new Date(s.checked_at*1000).toLocaleDateString(undefined,{month:"short",day:"numeric",year:"numeric"}):"—"}</td>}
          <td><Button variant="plain" className="crm-link" aria-label={"Preview "+r.company} onClick={()=>setPreview(id)}>Preview</Button></td>
        </tr>})}</tbody></table>
    </div>
    {!rows.length&&<div className="crm-empty" role="status">{loading?<SkeletonRows rows={5} label="Loading companies" />:standing.length&&!search&&!filterCount?"Research results will appear here as companies are indexed.":"No companies match this view."}</div>}
    <div className="crm-footer"><span aria-live="polite">{selected.length?selected.length+" selected":rows.length?"Showing "+(offset+1)+"–"+(offset+rows.length)+(more?"":" of "+(offset+rows.length)):"0 companies"}</span>
      <span className="crm-spacer"/><Button size="small" disabled={!offset} onClick={()=>change({...criteria,offset:Math.max(0,offset-limit)})}>Previous</Button>
      <Button size="small" disabled={!more} onClick={()=>change({...criteria,offset:offset+limit})}>Next</Button></div>
    {preview&&<div className="crm-overlay" onClick={()=>setPreview("")}><aside role="dialog" aria-modal="true" aria-label="Company preview" className="crm-drawer" onClick={e=>e.stopPropagation()}>
      <div className="crm-toolbar"><strong>Company preview</strong><span className="crm-spacer"/><Button autoFocus onClick={()=>setPreview("")}>Close</Button></div>
      {profile.isLoading&&<p>Opening company…</p>}{profile.error&&<p role="alert">{profile.error.message}</p>}
      {data&&<><div className="crm-identity">{avatar(data.company)}<span><h2>{data.company}</h2><small>{data.domain}</small></span></div>
        <p>{fieldValueText(data.fields.about) || fieldValueText(data.fields.business_activities) || "No description available."}</p>
        <dl>{[["Segment",segmentLabel(data.segment)],["Industry",data.classification?.sub_industry||data.classification?.industry],["Company size",fieldValueText(data.fields.employees)||fieldValueText(data.fields.employee_range)],["Founded",fieldValueText(data.fields.founded_year)],["Research",data.research?data.research.documents+" documents · "+data.research.passages+" passages":undefined]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v||"—"}</dd></div>)}</dl>
        {!!data.technology?.length&&<><h3>Technology signals</h3><div className="crm-tags">{data.technology.slice(0,12).map(t=><span key={t.name} className="crm-tag">{t.name}</span>)}</div></>}
        <Link className="btn btn--primary" to={link(preview)}>Open company record →</Link></>}
    </aside></div>}
  </div>;
}
