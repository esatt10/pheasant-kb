import { useEffect, useRef, useState } from "react";
import { request } from "../api/client";
import type { Member, SelectionRule } from "./builderTree";
import type { Group } from "./BuilderAsk";

export type CanvasRef = {kind:"kb"|"built"|"catalog";kb:string};
type Point = {x:number;y:number};
export type Layout = {
  positions: Record<string,Point>; target:Point|null; pinned:boolean;
  mode:"Folders"|"Taxonomy"; expanded:string[];hidden:string[];
  name:string; files:Member[]; explicit:Member[]|null; groups:Group[]; rules:SelectionRule[];
};
export const LAYOUT_VERSION = 2;
export const LAYOUT_VERSION_KEY = "pheasant:layout-version";
export function stampLayout(positions:Record<string,Point>):Record<string,Point> {
  return {...positions,[LAYOUT_VERSION_KEY]:{x:LAYOUT_VERSION,y:0}};
}
export function currentPositions(saved:Record<string,Point>|null|undefined):Record<string,Point> {
  if(!saved || (saved[LAYOUT_VERSION_KEY]?.x ?? 0) < LAYOUT_VERSION)return {};
  const {[LAYOUT_VERSION_KEY]:_,...positions}=saved;
  return positions;
}
export function canvasRequest(ref:CanvasRef,layout?:Layout,expected?:number) {
  const body=JSON.stringify({...ref,layout,expected});
  return request<{revision:number;layout?:Layout|null}>("/builder/canvas",{
    headers:{"x-pheasant-knowledge-base":""},method:"POST",body,
    keepalive:!!layout && body.length<15000
  });
}

export function useBuilderCanvas(ref:CanvasRef|null,layout:Layout,restore:(data:Layout|null)=>Promise<void>,moving:boolean) {
  const [ready,setReady]=useState(!ref);
  const [status,setStatus]=useState("");
  const [failure,setFailure]=useState("");
  const rev=useRef(0);
  const last=useRef("");
  const pending=useRef<Layout|null>(null);
  const writing=useRef<Promise<void>|null>(null);
  const failed=useRef(false);
  const owner=useRef(true);
  async function flush():Promise<boolean>{
    if(!ref)return true;
    if(writing.current)await writing.current;
    if(failed.current)return false;
    if(!pending.current){setStatus("Saved");return true;}
    const next=pending.current;
    pending.current=null;
    setStatus("Saving…");
    writing.current=canvasRequest(ref,next,rev.current).then(result=>{
      rev.current=result.revision;
      setStatus("Saved");
    }).catch(e=>{
      failed.current=true;
      setFailure(e instanceof Error?e.message:"Canvas could not be saved.");
    }).finally(()=>{writing.current=null;});
    await writing.current;
    return !failed.current && (!pending.current || flush());
  }
  useEffect(()=>{
    let active=true;
    if(ref) void canvasRequest(ref).then(async data=>{
      if(!active)return;
      rev.current=data.revision;
      await restore(data.layout??null);
      if(active){setStatus(data.revision?"Saved draft restored":"New canvas");setReady(true);}
    }).catch(e=>{if(active)setFailure(e instanceof Error?e.message:"Cannot open canvas.");});
    return ()=>{active=false;};
  },[]);
  useEffect(()=>{
    owner.current=true;
    function leave(){void flush();}
    window.addEventListener("pagehide",leave);
    return ()=>{owner.current=false;window.removeEventListener("pagehide",leave);void flush();};
  },[]);
  const key=ref && ready ? JSON.stringify(layout) : "";
  useEffect(()=>{
    if(!ref||!ready||failed.current||moving)return;

    if(!last.current){last.current=key;return;}
    if(last.current===key)return;
    last.current=key;
    pending.current=layout;
    setStatus("Unsaved changes");
    const timer=setTimeout(()=>{if(owner.current)void flush();},420);
    return ()=>clearTimeout(timer);
  },[ready,key,moving]);
  return {ready,status,failure,flush};
}
