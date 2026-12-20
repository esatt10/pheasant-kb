import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { canvasRequest, useBuilderCanvas, type CanvasRef, type Layout } from "./useBuilderCanvas";
import { Link, useSearchParams } from "react-router-dom";
import { downloadQuestionExport, onApiAuthChanged, onApiAuthRequired, request } from "../api/client";
import { knowledgeBases, type KnowledgeBaseEntry } from "../api/knowledgeBases";
import { addTaxonomy, loadCatalog, previewFile, type CatalogFile } from "../api/builderCatalog";
import { catalogTree, identity, reviewDrift, selectionExpression, type Branch, type Member, type LiveSelector, type SelectionRule } from "./builderTree";
import "./knowledgeBuilder.css";
import { BuilderAsk, exact, recoverGroups, type Group, type Tag } from "./BuilderAsk";
import { useCanvasRemoval } from "./canvasRemoval";
import { builderBranchPath } from "./builderBranchPath";
import { useBuilderViewport } from "./builderViewport";
import { canvasGeometry, routeCanvasLink } from "./builderCanvasGeometry";
import { BuilderQuestions, QuestionChip } from "./BuilderQuestions";
import { BuilderCompanionHistory } from "./BuilderCompanionHistory";
import { usePermissions } from "../state/permissions";
import { BuilderTopBar, type ExternalAskRequest } from "./BuilderTopBar";

type Focus = { id: string; name: string; description?: string; kb: string; kind: string; files: Member[]; file?: Member; selector?:LiveSelector };
type Scope = { id: string; revision: number };
type DocumentSet = { documents: Record<string, (Member & { groups?:Tag[] })[]> };
type PackageQuestionHit = { package_id:string; artifact_id:string; origin:string; source:string; path:string; revision:string|number; discovery_path:string|string[]; passages:{chunk_id:string;text:string;question_id?:string;evidence_revision?:number;locator?:{kind?:string;start?:number;end?:number}}[]; question_passages?:{chunk_id:string;text:string;question_id?:string;evidence_revision?:number;locator?:{kind?:string;start?:number;end?:number}}[] };
type Review = { plan_id: string; token: string; body: Record<string, unknown>; files: (Member & { groups?:Tag[] })[]; missing:Member[] };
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
  const [params,setParams]=useSearchParams();
  const kb=params.get("kb"), built=params.get("built");
  const canvas:CanvasRef|null=kb?{kind:"kb",kb}:built?{kind:"built",kb:built}:null;
  return <BuilderSession key={JSON.stringify([version,canvas])} canvas={canvas}
    navigate={next=>setParams(next?{[next.kind]:next.kb}:{})} />;
}

function BuilderSession({canvas,navigate}:{canvas:CanvasRef|null;navigate:(next:CanvasRef|null)=>void}) {
  const {can}=usePermissions();
  const [bases, setBases] = useState<KnowledgeBaseEntry[]>([]);
  const [scopes, setScopes] = useState<Scope[]>([]);
  const [catalogs, setCatalogs] = useState<Record<string, CatalogFile[]>>({});
  const [loading, setLoading] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [pages, setPages] = useState<Record<string, number>>({});
  const [mode, setMode] = useState<"Folders" | "Taxonomy">("Folders");
  const [filter, setFilter] = useState("");
  const [barQuery, setBarQuery] = useState("");
  const [resultsOpen, setResultsOpen] = useState(true);
  const [focus, setFocus] = useState<Focus | null>(null);
  const [preview, setPreview] = useState("");
  const [chosen, setChosen] = useState<Map<string, Member>>(new Map());
  const [explicit, setExplicit] = useState<Map<string, Member>>(new Map());
  const [rules, setRules] = useState<SelectionRule[]>([]);
  const [name, setName] = useState("");
  const [review, setReview] = useState<Review | null>(null);
  const [unavailable, setUnavailable] = useState<Member[]>([]);
  const [saved, setSaved] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<{path?: string; origin?: string; snippet?: string; text?: string}[] | null>(null);
  const [packageHits,setPackageHits] = useState<PackageQuestionHit[]>([]);
  const [questionPackageHits,setQuestionPackageHits] = useState<PackageQuestionHit[]>([]);
  const [exportBusy,setExportBusy]=useState("");
  const [exportError,setExportError]=useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [shared,setShared] = useState(false);
  const [access, setAccess] = useState("Checking workspace access…");
  const [locked, setLocked] = useState(false);
  const [initial, setInitial] = useState(true);
  const [showFiles, setShowFiles] = useState(false);
  const [drag, setDrag] = useState<{x:number;y:number;toX:number;toY:number;node:Focus} | null>(null);
  const [clipBounds,setClipBounds]=useState({x:0,y:0,width:0,height:0});
  const [lines, setLines] = useState<string[]>([]);
  const [positions, setPositions] = useState<Record<string, {x:number;y:number}>>({});
  const nodeDrag = useRef<{id:string;pointer:number;x:number;y:number;left:number;top:number;moved:boolean}|null>(null);
  const suppressNodeClick = useRef(false);
  const nodeStyle = (id:string) => positions[id] ? {transform:`translate(${positions[id].x}px, ${positions[id].y}px)`} : undefined;
  const board = useRef<HTMLDivElement>(null);
  const destination = useRef<HTMLDivElement>(null);
  const view = useBuilderViewport();
  const catalog = view.viewportRef;
  const [right,setRight] = useState(false);
  const [pinned,setPinned] = useState(false);
  const [manualPosition,setTargetPosition] = useState<{x:number;y:number}|null>(null);
  const [catalogWidth,setCatalogWidth] = useState(400);
  const [catalogHeight,setCatalogHeight] = useState(440);
  const [canvasMargin,setCanvasMargin] = useState(640);
  const [targetHeight,setTargetHeight] = useState(400);
  const branchList = useRef<HTMLDivElement>(null);
  const targetPosition = manualPosition ?? {x:Math.max(465,catalogWidth+78),y:12};
  const geometry = canvasGeometry(positions, targetPosition, {width:catalogWidth,height:catalogHeight,targetHeight},canvasMargin);
  const origin = useRef<{x:number;y:number}|null>(null);
  const fittedInitialView = useRef(false);
  useLayoutEffect(()=>{
    const viewport=catalog.current;
    const previous=origin.current;
    if(viewport){
      if(previous){
        viewport.scrollLeft+=(geometry.originX-previous.x)*view.scale;
        viewport.scrollTop+=(geometry.originY-previous.y)*view.scale;
      }else{
        // The DOM plane has a leading margin so negative coordinates can be
        // reached. Start at its logical origin rather than showing that margin.
        viewport.scrollLeft=Math.max(0,geometry.originX*view.scale-20);
        viewport.scrollTop=Math.max(0,geometry.originY*view.scale-20);
      }
    }
    origin.current={x:geometry.originX,y:geometry.originY};
  },[geometry.originX,geometry.originY,view.scale]);
  useLayoutEffect(()=>{
    const viewport=catalog.current;
    if(!viewport)return;
    const extendAtEdges=()=>{
      const edge=240;
      if(viewport.scrollLeft<edge || viewport.scrollTop<edge ||
        viewport.scrollLeft+viewport.clientWidth>viewport.scrollWidth-edge ||
        viewport.scrollTop+viewport.clientHeight>viewport.scrollHeight-edge) {
        setCanvasMargin(current=>current+1200);
      }
    };
    viewport.addEventListener("scroll",extendAtEdges);
    return ()=>viewport.removeEventListener("scroll",extendAtEdges);
  },[]);
  useLayoutEffect(()=>{
    const viewport=catalog.current,target=destination.current;
    if(!review || !showFiles || pinned || !viewport || !target)return;
    const frame=requestAnimationFrame(()=>{
      const box=target.getBoundingClientRect(),viewBox=viewport.getBoundingClientRect(),gutter=20;
      if(box.left<viewBox.left+gutter)viewport.scrollLeft-=viewBox.left+gutter-box.left;
      if(box.right>viewBox.right-gutter)viewport.scrollLeft+=box.right-viewBox.right+gutter;
      if(box.top<viewBox.top+gutter)viewport.scrollTop-=viewBox.top+gutter-box.top;
      if(box.bottom>viewBox.bottom-gutter)viewport.scrollTop+=box.bottom-viewBox.bottom+gutter;
    });
    return ()=>cancelAnimationFrame(frame);
  },[review,showFiles,pinned]);
  useLayoutEffect(()=>{
    const list=branchList.current, target=destination.current;
    if(!list || !target)return;
    const measure=()=>{
      const box=list.getBoundingClientRect();
      const scale=box.width/list.offsetWidth || 1;
      let extent=list.offsetWidth;
      for(const el of list.querySelectorAll(".builder-card")) {
        extent=Math.max(extent,(el.getBoundingClientRect().right-box.left)/scale);
      }
      setCatalogWidth(Math.ceil(extent));
      setCatalogHeight(Math.ceil(list.scrollHeight));
      setTargetHeight(target.offsetHeight);
    };
    const observer=new ResizeObserver(measure);
    observer.observe(list);observer.observe(target);measure();
    return ()=>observer.disconnect();
  },[pinned,locked,positions,open,right,mode,catalogs]);
  const targetDrag = useRef<{pointer:number;x:number;y:number;left:number;top:number} | null>(null);
  const [ask,setAsk] = useState(false);
  const [askInitialScope,setAskInitialScope] = useState<"all"|"focus"|"draft">("all");
  const askNonce = useRef(0);
  const [askRequest,setAskRequest] = useState<ExternalAskRequest | null>(null);
  function triggerInlineAsk(request: Omit<ExternalAskRequest, "nonce">) {
    askNonce.current += 1;
    setAsk(false);
    setAskRequest({ ...request, nonce: askNonce.current });
  }
  const [groups,setGroups] = useState<Group[]>([]);
  const [menu,setMenu] = useState<{x:number;y:number;node?:Focus}|null>(null);
  const menuReturnFocus=useRef<HTMLElement|null>(null);
  function openMenu(node:Focus|undefined,x:number,y:number,returnFocus?:HTMLElement|null) {
    if(returnFocus)menuReturnFocus.current=returnFocus;
    if(node)inspect(node);
    setMenu({x:Math.max(4,Math.min(x,window.innerWidth-242)),y:Math.max(4,Math.min(y,window.innerHeight-335)),node});
    requestAnimationFrame(()=>document.querySelector<HTMLElement>(".builder-menu button")?.focus());
  }
  const removal = useCanvasRemoval<Focus>(openMenu);
  function hideNode(node:Focus) {
    removal.hide(node.id);
    setFocus(null);focused.current="";previewEpoch.current++;setPreview("");setMenu(null);
  }
  const [drawing,setDrawing] = useState(false);
  const [rect,setRect] = useState<{x:number;y:number;x2:number;y2:number}|null>(null);
  const nodes = useRef(new WeakMap<Element,Focus>());
  const [previewKey,setPreviewKey] = useState("");
  const [summaries,setSummaries] = useState<Record<string,{text?:string;error?:string}>>({});
  const [selectionSummary,setSelectionSummary] = useState("");
  const [questionsOpen,setQuestionsOpen] = useState(false);
  useEffect(()=>{
    function dismiss(restore=false){setMenu(null);if(restore){requestAnimationFrame(()=>menuReturnFocus.current?.focus());}}
    function escape(e:KeyboardEvent){if(e.key==="Escape"){dismiss(true);setDrawing(false);setRect(null);setAsk(false);setQuestionsOpen(false);}}
    const click=()=>dismiss();
    window.addEventListener("click",click);window.addEventListener("keydown",escape);
    return ()=>{window.removeEventListener("click",click);window.removeEventListener("keydown",escape);};
  },[]);
  function fileFocus(f:Member):Focus {
    return {id:identity(f),file:f,files:[f],name:f.path,kind:"file",kb:f.origin,description:f.description};
  }
  function addGroup(group:Group) {
    setGroups(prev=>[group,...prev]);setOpen(prev=>new Set(prev).add(group.uid));setAsk(false);setDrawing(false);
    inspect(groupFocus(group));catalog.current?.scrollTo(0,0);
  }
  function groupFocus(g:Group):Focus {
    return {id:g.uid,files:g.members,name:g.name,kind:"group",kb:g.scope,description:[g.kind,g.query,g.scope].filter(Boolean).join(" · ")};
  }
  function collect(members:Member[],kind:"manual"|"drawn",scope:string) {
    const unique = [...new Map(members.map(f=>[identity(f),f])).values()];
    if (!unique.length) {setError("Expand a source and draw across its files or folders.");return;}
    const label=window.prompt("Name this group",scope.slice(0,128))?.trim();
    if(label) addGroup({uid:crypto.randomUUID(),kind,name:label.slice(0,128),scope,query:"",members:unique});
  }
  async function summarize(f:Member,key:string) {
    setSummaries(prev=>({...prev,[key]:{}}));
    try {
      const {summary}=await post<{summary:string}>("/builder/summary",{knowledge_base:f.origin,id:f.id,source:f.source,path:f.path});
      setSummaries(prev=>({...prev,[key]:{text:summary}}));
    } catch(e){setSummaries(prev=>({...prev,[key]:{error:message(e)}}));}
  }
  const summary = summaries[previewKey];
  const previewEpoch = useRef(0);
  const focused = useRef("");
  const files = useMemo(() => Array.from(chosen.values()), [chosen]);
  const questionTarget = focus?.selector
    ? selectionExpression([], [{include:true,selector:focus.selector}])
    : focus?.files.length ? selectionExpression(focus.files) : undefined;
  const nodeQuestions = questionTarget ? {expression:questionTarget} : null;
  const draftQuestions = saved
    ? {composition_id:saved,target:questionTarget}
    : {expression:selectionExpression([...explicit.values()],rules),target:questionTarget};
  const topBarDraftScope = saved ? {composition_id:saved} : {expression:selectionExpression(files)};
  const topBarSelection = focus && nodeQuestions
    ? {label:focus.name,files:focus.files,scope:{expression:selectionExpression(focus.files)}}
    : null;
  const inDraft = focus?.files.some(file=>chosen.has(identity(file)));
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
  const built=canvas?.kind==="built";
  const layout:Layout={
    positions,target:manualPosition,pinned,right,mode,expanded:[...open],hidden:[...removal.hiddenIds],
    name:built && saved?"":name,files:built && saved?[]:files.map(exact),
    explicit:built && saved?[]:[...explicit.values()].map(exact),
    groups:built && saved?[]:groups.map(g=>({...g,members:g.members.map(exact)})),
    rules:built && saved?[]:rules.map(r=>r.selector.type === "files" ? {...r,selector:{type:"files",files:r.selector.files.map(exact)}} : r)
  };
  const persistence=useBuilderCanvas(canvas ?? {kind:"catalog",kb:"catalog"},layout,async data=>{
    const expanded=new Set(data?.expanded ?? (canvas?.kind === "kb"?["kb:"+canvas.kb]:[]));
    if(built && !(data?.files.length || data?.groups.length || data?.rules?.length || data?.name)){
      const result=await request<DocumentSet>("/scopes/"+encodeURIComponent(canvas!.kb)+"/explain",unbound);
      const docs=result.documents[canvas!.kb];
      setSaved(canvas!.kb);setName(canvas!.kb);setGroups(recoverGroups(docs));
      setChosen(new Map(docs.map(f=>[identity(f),f])));
      setExplicit(new Map());
    }else{
      setName(data?.name??"");setGroups(data?.groups??[]);
      setChosen(new Map((data?.files??[]).map(f=>[identity(f),f])));
      setExplicit(new Map((data?.explicit ?? data?.files ?? []).map(f=>[identity(f),f])));
    }
    setRules(data?.rules??[]);
    setPositions(data?.positions??{});setTargetPosition(data?.target??null);
    setPinned(data?.pinned??false);setRight(data?.right??false);setMode(data?.mode??"Folders");
    removal.setHiddenIds(new Set(data?.hidden??[]));
    const ids=Array.from(expanded).filter(k=>k.startsWith("kb:")).map(k=>k.slice(3));
    await Promise.all(ids.map(async id=>{
      try { const docs=await loadCatalog(id);setCatalogs(prev=>({...prev,[id]:docs})); }
      catch {expanded.delete("kb:"+id);}
    }));
    setOpen(expanded);
  },false);
  useLayoutEffect(()=>{
    const viewport=catalog.current,target=destination.current;
    if(fittedInitialView.current || initial || !persistence.ready || pinned || !viewport || !target)return;
    const frame=requestAnimationFrame(()=>{
      const viewBox=viewport.getBoundingClientRect(),targetBox=target.getBoundingClientRect();
      if(targetBox.right>viewBox.right-20 || targetBox.bottom>viewBox.bottom-20)view.fit();
      fittedInitialView.current=true;
    });
    return ()=>cancelAnimationFrame(frame);
  },[initial,persistence.ready,pinned,view.fit,catalogWidth,catalogHeight,targetHeight,catalogs]);
  async function switchCanvas(next:CanvasRef|null) {
    if(await persistence.flush())navigate(next);
  }
  const mutable = persistence.ready && !busy && !saved && !review;
  const origins = new Set(files.map(f => f.origin));
  const input = filter.trim().toLocaleLowerCase();

  useEffect(() => {
    let active = true;
    const off = onApiAuthRequired(() => { setLocked(true); previewEpoch.current++; });
    knowledgeBases.list().then(list => {
      if (active) {
        setBases(
          list.knowledge_bases.filter(
            k =>
              (k.lifecycle === "active" || k.kind === "configured") &&
              k.composition_mode !== "reference" &&
              k.kind !== "composed" &&
              k.kind !== "task",
          ),
        );
      }
    }).catch(e => { if (active) setError(message(e)); }).finally(() => { if (active) setInitial(false); });
    request<{ scopes: Scope[]; shared?: boolean }>("/scopes", unbound).then(data => {
      if (active) { setShared(!!data.shared); setScopes(data.scopes); setAccess(""); }
    }).catch(e => { if (active) setAccess(/verified person/i.test(message(e)) ?
      "Sign in with a personal account to save a private knowledge base." : message(e)); });
    return () => { active = false; off(); };
  }, []);

  const appliedUnion = useRef(false);
  useEffect(() => {
    if (appliedUnion.current || !bases.length || !mutable || files.length > 0) return;
    const raw = new URLSearchParams(window.location.search).get("union") ?? "";
    const wanted = raw.split(",").map(s => s.trim()).filter(Boolean);
    if (!wanted.length) return;
    appliedUnion.current = true;
    for (const id of wanted) {
      const kb = bases.find(b => b.id === id);
      if (kb) void addBase(kb);
    }
  }, [bases, mutable, files.length]);

  function inspect(node: Focus) {
    focused.current = node.id;
    setFocus(node); setHits(null); setSelectionSummary("");
    const epoch = ++previewEpoch.current;
    setPreview("");setPreviewKey("");
    if (!node.file) return;
    setPreview("Opening file…");
    void previewFile(node.kb, node.file).then(({text,digest}) => {
      if (epoch === previewEpoch.current) {
        setPreview(text || "No readable text was returned.");
        if(text) setPreviewKey(JSON.stringify([exact(node.file!),digest || text]));
      }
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
  async function addBase(kb: KnowledgeBaseEntry) {
    if (!mutable) return;
    try {
      const docs = catalogs[kb.id] ?? await loadCatalog(kb.id);
      setCatalogs(prev => ({...prev, [kb.id]: docs}));
      change(docs.map(doc => ({...doc, origin: kb.id})),false,{type:"kb",kb:kb.id});
    } catch (e) { setError(message(e)); }
  }
  async function addAllResults() {
    if (!mutable) return;
    try {
      const loaded = await Promise.all(visible.map(async kb => ({kb, docs: catalogs[kb.id] ?? await loadCatalog(kb.id)})));
      setCatalogs(prev => ({...prev, ...Object.fromEntries(loaded.map(({kb, docs})=>[kb.id, docs]))}));
      for(const {kb,docs} of loaded) change(docs.map(doc=>({...doc,origin:kb.id})),false,{type:"kb",kb:kb.id});
    } catch(e) { setError(message(e)); }
  }
  function change(members: Member[], remove = false, selector?:LiveSelector) {
    if (!mutable) return;
    const addedRules = selector ? 1 : remove && rules.some(r=>r.include) ? Math.ceil(members.length/1000) : 0;
    if(rules.length + addedRules > 100){setError("This draft has too many selection changes. Start a new draft to simplify it.");return;}
    setError(""); setUnavailable([]);
    if(selector) setRules(prev=>[...prev,{include:!remove,selector}]);
    else if(remove && rules.some(r=>r.include)) {
      const exclusions:SelectionRule[]=[];
      for(let i=0;i<members.length;i+=1000) exclusions.push({include:false,selector:{type:"files",files:members.slice(i,i+1000).map(exact)}});
      setRules(prev=>[...prev,...exclusions]);
    }
    setExplicit(prev=>{
      const next=new Map(prev);
      for(const member of members) {
        if(remove)next.delete(identity(member));
        else if(!selector)next.set(identity(member),member);
      }
      return next;
    });
    setChosen(prev => {
      const next = new Map(prev);
      for (const member of members) {
        if (remove) next.delete(identity(member)); else next.set(identity(member), member);
      }
      return next;
    });
  }
  function reset() {
    removal.restoreAll();setPositions({});setTargetPosition(null);setGroups([]);setRules([]);setAsk(false);setDrawing(false);setChosen(new Map());setExplicit(new Map()); setName(""); setReview(null); setFocus(null); focused.current = ""; previewEpoch.current++; setPreview(""); setSaved(""); setHits(null);
    setError(""); setUnavailable([]); setShowFiles(false); setQuery("");
  }
  async function run(label: string, fn: () => Promise<void>) {
    if (busy) return;
    setBusy(label); setError("");
    try { await fn(); } catch (e) { setError(message(e)); } finally { setBusy(""); }
  }
  function plan() {
    const id = name.trim();
    if (id.includes("/")) { setError("Choose a name without a slash."); return; }
    if (!id || !files.length) return;
    setUnavailable([]);
    void run("Checking file access…", async () => {
      const provenance = groups.map(g=>({...g,members:g.members.filter(f=>{
        const linked=chosen.get(identity(f));return linked?.source===f.source && linked.path===f.path;
      }).map(exact)})).filter(g=>g.members.length);
      const expression = selectionExpression([...explicit.values()],rules);
      const operations = ((expression.items as {rules?:unknown[]}[] | undefined)?.[0]?.rules ?? []);
      if(operations.length > 100) throw new Error("This draft has too many selection changes. Start a new draft to simplify it.");
      const body = { changes: { [id]: {...expression,groups:provenance} }, expected: { [id]: 0 }, idempotency_key: crypto.randomUUID() };
      const data = await post<DocumentSet & { plan_id: string; token: string }>("/scope-plans", body);
      const current = data.documents[id];
      const {missing, changed} = reviewDrift(files, current);
      const missingExact = reviewDrift([...explicit.values()],current).missing;
      if (missingExact.length || new Set(current.map(identity)).size !== current.length || (changed && !rules.some(r=>r.include))) {
        setUnavailable(missingExact);
        throw new Error(missingExact.length ? `${plural(missingExact.length)} no longer available at the selected location. Review the list below.` :
          "The available files changed. Refresh the catalog and review the selection again.");
      }
      setAsk(false);setDrawing(false);setReview({ body, token: data.token, plan_id: data.plan_id, files: current, missing });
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
      const next:CanvasRef={kind:"built",kb:id};
      const initialLayout={...layout,name:"",files:[],explicit:[],groups:[],rules:[]};
      await persistence.flush();
      try {await canvasRequest(next,initialLayout,0);}
      catch(e) {setError("KB saved. Layout could not be copied. "+message(e));setReview(null);setSaved(id);return;}
      navigate(next);
    });
  }
  function search() {
    void run("Searching…", async () => {
      setHits(null);
      setPackageHits([]);setQuestionPackageHits([]);
      const result = await post<{ results: NonNullable<typeof hits>; packages?:PackageQuestionHit[]; also_found_via_questions?:PackageQuestionHit[] }>("/builder/packages",
        { composition_id: saved, query: query.trim(), limit: 10 });
      setHits(result.results || []);
      setPackageHits(result.packages ?? []);
      setQuestionPackageHits(result.also_found_via_questions ?? []);
    });
  }
  async function exportQuestions(purpose:"okf"|"training"|"evaluation") {
    if(!saved || !can("security.manage") || exportBusy)return;
    setExportBusy(purpose);setExportError("");
    try{await downloadQuestionExport(saved,purpose);}
    catch(e){setExportError(message(e));}
    finally{setExportBusy("");}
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
      setClipBounds({x:Math.max(0,clip.left-root.left-18),y:pinned?0:clip.top-root.top,
        width:pinned?root.width:clip.width+18,height:pinned?root.height:clip.height});
      const paths: string[] = [];
      const linkedNodes=Array.from(surface.querySelectorAll<HTMLElement>("[data-linked='true']"));
      for (const [wireIndex,node] of linkedNodes.entries()) {
        const box = node.getBoundingClientRect();
        const y = box.top + box.height / 2;
        if (y < clip.top || y > clip.bottom || box.right > clip.right + 1) continue;
        if(box.right < clip.left || (!pinned && (end.left>clip.right || end.right<clip.left || end.top>clip.bottom || end.bottom<clip.top))) continue;
        const reversed=end.right<box.left;
        const start={x:(reversed?box.left:box.right)-root.left,y:y-root.top};
        const laneCount=linkedNodes.length;
        const laneHeight=Math.max(24,end.height-110);
        const finish={x:(reversed?end.right:end.left)-root.left,y:end.top+55+laneHeight*(wireIndex+1)/(laneCount+1)-root.top};
        const obstacles=Array.from(surface.querySelectorAll<HTMLElement>(".builder-card"))
          .filter(item=>item!==node)
          .map(item=>{const rect=item.getBoundingClientRect();return DOMRect.fromRect({x:rect.left-root.left,y:rect.top-root.top,width:rect.width,height:rect.height});});
        paths.push(routeCanvasLink(start,finish,obstacles));
      }
      for (const child of surface.querySelectorAll<HTMLElement>(".builder-branches > li > .builder-card")) {
        const parent = child.parentElement?.parentElement?.parentElement?.querySelector<HTMLElement>(":scope > .builder-card");
        if (!parent) continue;
        const a = parent.getBoundingClientRect(), b = child.getBoundingClientRect();
        if (Math.max(a.bottom,b.bottom)<clip.top || Math.min(a.top,b.top)>clip.bottom || Math.max(a.right,b.right)<clip.left || Math.min(a.left,b.left)>clip.right) continue;
        paths.push(builderBranchPath(a,b,root,right));
      }
      setLines(paths);
    }
    const update = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(draw); };
    const observer = new ResizeObserver(update);
    observer.observe(surface); observer.observe(target); observer.observe(viewport);
    const dock=surface.querySelector(".builder-dock");
    dock?.addEventListener("scroll",update);
    viewport.addEventListener("scroll", update);
    update();
    return () => { cancelAnimationFrame(frame); observer.disconnect(); dock?.removeEventListener("scroll",update); viewport.removeEventListener("scroll", update); };
  }, [chosen, open, trees, mode, filter, pages, bases, focus, review, saved, showFiles, locked, groups, view.zoom, right, ask, pinned, targetPosition.x, targetPosition.y, removal.hiddenIds, positions]);

  function card(node: Focus, expanded: boolean, click: () => void, count?: number) {
    const selected = node.files.filter(file => chosen.has(identity(file))).length;
    const all = !!selected && selected === node.files.length && (node.kind !== "kb" || !!catalogs[node.kb]);
    const linked = selected > 0 && (!expanded || !!node.file);
    const label = node.file ? node.file.path : node.name;
    const hold = removal.removalHandlers(node);
    return <div className={`builder-card${focus?.id === node.id ? " focused" : ""}${selected ? " allocated" : ""}`}
      ref={el=>{if(el)nodes.current.set(el,node);}}
      data-linked={linked} data-kind={node.kind}>
      <button type="button" className="builder-node" {...hold}
        onPointerDown={e=>{hold.onPointerDown(e);if(e.button!==0 || drawing)return;e.stopPropagation();e.currentTarget.setPointerCapture(e.pointerId);const pos=positions[node.id] ?? {x:0,y:0};nodeDrag.current={id:node.id,pointer:e.pointerId,x:e.clientX,y:e.clientY,left:pos.x,top:pos.y,moved:false};}}
        onPointerMove={e=>{hold.onPointerMove(e);const d=nodeDrag.current, world=view.worldRef.current;if(!d || d.pointer!==e.pointerId || !world)return;const dx=e.clientX-d.x,dy=e.clientY-d.y;if(!d.moved && Math.hypot(dx,dy)<10)return;d.moved=true;const bounds=world.getBoundingClientRect(), scale=bounds.width/world.offsetWidth || 1;
          setPositions(prev=>({...prev,[d.id]:{x:d.left+dx/scale,y:d.top+dy/scale}}));}}
        onPointerUp={e=>{hold.onPointerUp(e);if(nodeDrag.current?.pointer===e.pointerId){suppressNodeClick.current=nodeDrag.current.moved;nodeDrag.current=null;}}}
        onPointerCancel={e=>{hold.onPointerCancel(e);nodeDrag.current=null;}}
        onClickCapture={e=>{hold.onClickCapture(e);if(suppressNodeClick.current){suppressNodeClick.current=false;e.preventDefault();e.stopPropagation();}}}
        onClick={click} title={node.description || label}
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
            change(drag.node.files,false,drag.node.selector);
          }
          setDrag(null);
        }}
        onClick={e => {
          const rect = e.currentTarget.getBoundingClientRect();
          if (e.detail && (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom)) return;
          if (focused.current !== node.id) inspect(node);
          change(node.files, all,node.selector);
        }}>{all ? "✓" : "+"}</button>}
      {node.files.length>0 && <QuestionChip
        className="builder-node-question"
        scope={{expression:node.selector ? selectionExpression([], [{include:true,selector:node.selector}]) : selectionExpression(node.files)}}
        open={()=>{if(focused.current!==node.id)inspect(node);setQuestionsOpen(true);}} />}
    </div>;
  }
  function children(kb: string, group: Map<string, Branch>, parent: string): React.ReactNode {
    const nodes = Array.from(group.values()).filter(b=>!removal.hiddenIds.has(b.key)).sort(order);
    const page = pages[parent] || 30;
    return <ul className="builder-branches">
      {nodes.slice(0, page).map(branch => {
        const node: Focus = { id: branch.key, name: branch.kind === "source" && branch.label.startsWith(kb + "~") ? branch.label.slice(kb.length + 1) : branch.label, kind: branch.kind, kb, files: Array.from(branch.files.values()),
          file: branch.file, selector:branch.selector, description: branch.file?.description ?? (branch.kind === "topic" ?
            "This topic links the whole files in its branch, including those under nested headings." : undefined) };
        const expanded = open.has(branch.key);
        return <li key={branch.key} style={nodeStyle(branch.key)}>{card(node, expanded, () => { inspect(node); if (!branch.file) toggle(branch.key); })}
          {expanded && !branch.file && children(kb, branch.children, branch.key)}
        </li>;
      })}
      {nodes.length > page && <li><button className="btn" onClick={() => setPages(p => ({ ...p, [parent]: page + 30 }))}>Show more ({nodes.length - page})</button></li>}
    </ul>;
  }
  if (locked) return <div className="page"><h1>Knowledge Builder</h1><p>Sign in to view your catalog.</p></div>;
  const visible = bases.filter(k=>!canvas || (built?origins.has(k.id):k.id===canvas.kb)).filter(k=>!removal.hiddenIds.has("kb:"+k.id)).filter(k => !input || [k.id, k.name, k.description].join(" ").toLocaleLowerCase().includes(input));
  const displayed = review?.files || files;
  const included = focus && focus.files.length > 0 && focus.files.every(f => chosen.has(identity(f)));
  const target = <div className={"builder-target" + (drag ? " accepting" : "") + (!pinned ? " floating" : "")} ref={destination}
      onDragOver={e=>{if(mutable)e.preventDefault();}}
      onDrop={e=>{e.preventDefault(); const id=e.dataTransfer.getData("text/pheasant-kb"); const found=bases.find(k=>k.id===id); if(found)void addBase(found);}}
      style={!pinned ? {left:targetPosition.x,top:targetPosition.y} : undefined}>
          <div className="builder-target-controls">
            {!pinned && <button type="button" className="builder-target-handle" aria-label="Move knowledge base" title="Drag to move" onPointerDown={e=>{
              if(e.button!==0)return; e.stopPropagation(); e.currentTarget.setPointerCapture(e.pointerId);
              targetDrag.current={pointer:e.pointerId,x:e.clientX,y:e.clientY,left:targetPosition.x,top:targetPosition.y};
            }} onPointerMove={e=>{
              const d=targetDrag.current, world=view.worldRef.current;
              if(!d || d.pointer!==e.pointerId || !world)return;
              const scale=world.getBoundingClientRect().width / world.offsetWidth || 1;
              setTargetPosition({x:d.left+(e.clientX-d.x)/scale,y:d.top+(e.clientY-d.y)/scale});
            }} onPointerUp={()=>{targetDrag.current=null;}} onPointerCancel={()=>{targetDrag.current=null;}}>⠿ Move</button>}
            <button type="button" className="btn" onClick={()=>setPinned(!pinned)}>{pinned ? "Unpin to canvas" : "Pin to dock"}</button>
          </div>
          <small><Glyph kind="kb" /> {saved ? "Composed knowledge base" : review ? "Review selection" : "New knowledge base"}</small>
          {saved ? <h2>{saved}</h2> : <input aria-label="Knowledge base name" placeholder="Name your knowledge base" maxLength={128} disabled={!mutable}
            value={name} onChange={e => setName(e.target.value)} />}
          <button className="builder-count" onClick={() => setShowFiles(!showFiles)} aria-expanded={showFiles}>
            {plural(displayed.length)} from {new Set(displayed.map(f=>f.origin)).size} {new Set(displayed.map(f=>f.origin)).size === 1 ? "KB" : "KBs"} {showFiles ? "⌃" : "⌄"}
          </button>
          {showFiles && <div className="builder-members">{displayed.map(doc => <div key={identity(doc)}>
            <button onClick={() => inspect({id:identity(doc), file:doc, files:[doc], name:doc.path, kind:"file", kb:doc.origin})}>
              <strong>{doc.path}</strong><small>{doc.origin} / {doc.source}</small>
            </button>
            {mutable && <button aria-label={"Remove " + doc.path} onClick={() => change([doc], true)}>×</button>}
          </div>)}</div>}
          {!!unavailable.length && <div role="status"><p>These selections are no longer available at their original locations:</p>
            <div className="builder-members">{unavailable.map(f => <div key={identity(f)}><div style={{padding:"8px 10px",minWidth:0}}><strong>{f.path}</strong><small>{f.origin} / {f.source}</small></div></div>)}</div>
            <button className="btn" disabled={!!busy} onClick={() => { change(unavailable, true); }}>Remove unavailable files</button>
            <p>After removing them, review the selection again before building.</p></div>}
          {access && <p>{access}</p>}
          {!saved && !review && <><p>Connect files with + or drag a connector here. Connected knowledge bases, sources, folders and topics include future matching files; individual files and groups stay fixed. {shared ? "Anyone using this shared token can open and edit these builds." : "The private KB follows source permissions."}</p>
            <button className="builder-primary" disabled={!!access || !!busy || !files.length || !name.trim() || scopes.some(s => s.id === name.trim())} onClick={plan}>Review files</button>
            {scopes.some(s => s.id === name.trim()) && <p>This name is already in use.</p>}</>}
          {review && <><p>These are the files available now. {review.files.filter(f=>!chosen.has(identity(f))).length > 0 && `${plural(review.files.filter(f=>!chosen.has(identity(f))).length)} added since the draft was selected. `}{review.missing.length > 0 && `${plural(review.missing.length)} no longer match the live selection. `}Connected knowledge bases, sources, folders and topics continue to include new matching files. Individual files and groups stay fixed.</p>
            <div className="builder-actions"><button className="btn" disabled={!!busy} onClick={() => setReview(null)}>Back</button>
            <button className="builder-primary" disabled={!!busy} onClick={apply}>Build KB</button></div></>}
          {saved && <><div className="builder-actions"><button className="btn" disabled={!!busy} onClick={() => {
            const revision=scopes.find(s=>s.id===saved)?.revision;
            setGroups(prev=>[{uid:crypto.randomUUID(),name:saved,kind:"parent",query:"",scope:"Built KB · revision "+revision,members:files},...prev]);
            setExplicit(new Map(files.map(file=>[identity(file),file])));setRules([]);
            setName(""); setSaved(""); setQuery(""); setHits(null);
          }}>Use as a starting point</button></div>
          <form onSubmit={e => { e.preventDefault(); if (query.trim() && !busy) search(); }}>
            <input aria-label="Search this KB" value={query} placeholder="Search or ask this KB" onChange={e => setQuery(e.target.value)} />
            <div className="builder-actions">
              <button type="submit" className="builder-primary" disabled={!query.trim() || !!busy}>Search</button>
              <button type="button" className="btn" disabled={!query.trim() || !!busy} onClick={() => triggerInlineAsk({
                question: query.trim(),
                scope: "draft",
                explicitScope: { composition_id: saved },
                label: saved,
                fileCount: files.length || 1,
              })}>Ask</button>
            </div>
          </form></>}
          {saved && can("security.manage") && <details className="builder-question-export">
            <summary>Export question package</summary>
            <p>Choose a purpose to create and download an authorized package.</p>
            <div className="builder-actions">{(["okf","training","evaluation"] as const).map(purpose=><button key={purpose} className="btn" disabled={!!exportBusy} onClick={()=>void exportQuestions(purpose)}>{exportBusy===purpose ? "Preparing…" : "Download "+purpose}</button>)}</div>
            {exportError && <p role="alert">{exportError}</p>}
          </details>}
          {busy && <p role="status">{busy}</p>}
        </div>;
  return <div className="knowledge-builder">
    <header className="builder-header">
      <div><small>Workspace / {canvas ? "KB canvas" : "Catalog"}</small><h1>Knowledge Builder</h1></div>
      {shared ? <small>Shared-token workspace</small> : <Link className="btn" to="/boards">Private boards</Link>}
      <select aria-label="Knowledge base canvas" disabled={!!busy || !persistence.ready} value={canvas?.kind==="kb"?canvas.kb:""} onChange={e=>void switchCanvas(e.target.value?{kind:"kb",kb:e.target.value}:null)}>
        <option value="">{built?"Source canvases":"All KBs · catalog"}</option>
        {bases.map(k=><option key={k.id} value={k.id}>{k.name} · {k.kind === "configured" ? "Configured" : k.kind === "short" ? "Short-lived" : "Long-lived"}</option>)}
      </select>
      {canvas && <button className="btn" disabled={!!busy} onClick={()=>void switchCanvas(null)}>Catalog</button>}
      <small role="status">{persistence.status} · {canvas ? "Canvas" : "Catalog draft"}</small>
      <button className="btn" disabled={!persistence.ready || !!busy} onClick={()=>void persistence.flush()}>Save now</button>
      <Link className="btn" to="/">Back to knowledge base</Link>
      <select aria-label="Open a composed knowledge base" disabled={!!busy || !persistence.ready} value={saved} onChange={e => {if(e.target.value)void switchCanvas({kind:"built",kb:e.target.value});}}>
        <option value="">Open a built KB</option>
        {scopes.map(s => <option key={s.id} value={s.id}>{s.id}</option>)}
      </select>
      <button className="btn" disabled={!!busy} onClick={() => {
        if(built){void switchCanvas(null);return;}
        if ((!files.length && !groups.length && !name) || window.confirm("Clear this draft and start a new knowledge base?")) reset();
      }}>New KB</button>
    </header>
    {persistence.failure && <div className="builder-error" role="alert">{persistence.failure} <button onClick={()=>window.location.reload()}>Reload canvas</button> <button onClick={()=>navigate(null)}>Return to catalog</button></div>}
    {error && <div className="builder-error" role="alert">{error} <button onClick={() => setError("")}>Dismiss</button></div>}
    {!persistence.ready && !persistence.failure && <p role="status">Opening canvas…</p>}
    <div className="builder-surface" ref={board} style={{visibility:persistence.ready?"visible":"hidden"}}>
      <svg className="builder-links" aria-hidden="true">
        <defs><clipPath id="builder-clip" clipPathUnits="userSpaceOnUse"><rect {...clipBounds} /></clipPath></defs>
        <g clipPath="url(#builder-clip)">{lines.map((path, i) => <path key={i} d={path} />)}</g>
        {drag && <path className="dragging" d={`M${drag.x} ${drag.y} L${drag.toX} ${drag.toY}`} />}
      </svg>
      <section className="builder-browser" aria-label="Knowledge catalog">
        <div className="builder-tools">
          <BuilderTopBar
            draft={{scope:topBarDraftScope,files,label:saved||name||"Current draft"}}
            selection={topBarSelection}
            query={barQuery}
            onQueryChange={setBarQuery}
            mutable={mutable}
            onInspect={hit=>inspect(fileFocus(hit))}
            onConnect={matched=>change(matched)}
            askRequest={askRequest}
            onGroupByConcept={(question,scope)=>{
              setQuery(question);
              setAskInitialScope(scope==="selection"?"focus":"draft");
              setAsk(true);
            }}
          />
        </div>
        <p className="builder-workspace-hint">Use Find or Ask above to search and answer within your scope. Group by concept adds matching files as a group.</p>
        <div className="builder-tools canvas-tools">
          <div role="group" aria-label="Catalog view">{(["Folders","Taxonomy"] as const).map(m => <button key={m} aria-pressed={mode === m} onClick={() => setMode(m)}>{m}</button>)}</div>
          <button aria-pressed={ask} disabled={!mutable} title="Find files by concept and add them as a group" onClick={()=>{setAskInitialScope("all");setAsk(!ask);}}>Group by concept</button>
          <button aria-pressed={drawing} disabled={!mutable} onClick={()=>setDrawing(!drawing)}>{drawing?"Cancel drawing":"Draw group"}</button>
          <button aria-pressed={right} onClick={()=>{setRight(!right);view.reset();}}>Rightward tree</button>
          <button onClick={()=>setOpen(new Set())}>Collapse all</button>
          {removal.hiddenIds.size>0 && <button onClick={removal.restoreAll} title="Restore hidden canvas items">Restore hidden ({removal.hiddenIds.size})</button>}
          <button onClick={()=>{setPositions({});setTargetPosition(null);requestAnimationFrame(view.fit);}}>Arrange canvas</button>
          {view.toolbar}
        </div>
        {ask && <BuilderAsk key={query+askInitialScope} bases={bases} focus={focus} files={files} initialQuestion={query} initialScope={askInitialScope} close={()=>setAsk(false)}
          create={addGroup} inspect={f=>inspect(fileFocus(f))}/>}
        <div className={"builder-tree"+(drawing?" drawing":"")} ref={catalog} {...view.viewportProps}
          aria-label="Catalog canvas. Drag the background to pan. Right click to add a group."
          onContextMenu={e=>{
            e.preventDefault();
            const el=(e.target as Element).closest(".builder-card");
            const node=el?nodes.current.get(el):undefined;
            openMenu(node,e.clientX,e.clientY,el?.querySelector<HTMLElement>(".builder-node"));
          }}
          onKeyDown={e=>{if(e.key!=="F10"||!e.shiftKey)return;const el=(e.target as Element).closest(".builder-card");const node=el?nodes.current.get(el):undefined;if(!node)return;e.preventDefault();const box=el!.getBoundingClientRect();openMenu(node,box.left,box.bottom,el!.querySelector<HTMLElement>(".builder-node"));}}
          onPointerDownCapture={e=>{
            if(!drawing || e.button!==0 || (e.target as Element).closest(".builder-target"))return;
            e.preventDefault();e.stopPropagation();e.currentTarget.setPointerCapture(e.pointerId);
            setRect({x:e.clientX,y:e.clientY,x2:e.clientX,y2:e.clientY});
          }}
          onPointerMoveCapture={e=>{if(rect)setRect({...rect,x2:e.clientX,y2:e.clientY});}}
          onPointerCancelCapture={()=>setRect(null)}
          onPointerUpCapture={e=>{
            if(!rect)return;
            e.stopPropagation();setRect(null);setDrawing(false);
            const members:Member[]=[];
            for(const el of e.currentTarget.querySelectorAll(".builder-card")){
              const b=el.getBoundingClientRect();
              if(b.right<Math.min(rect.x,e.clientX)||b.left>Math.max(rect.x,e.clientX)||b.bottom<Math.min(rect.y,e.clientY)||b.top>Math.max(rect.y,e.clientY))continue;
              const n=nodes.current.get(el);
              if(n && (n.kind!=="kb"||catalogs[n.kb]))members.push(...n.files);
            }
            collect(members,"drawn","Canvas selection");
          }}>
          <div className={"builder-viewport-world"+(right?" tree-right":"")} ref={view.worldRef} style={{...view.worldStyle, paddingLeft:geometry.originX, paddingTop:geometry.originY, minWidth:geometry.width, minHeight:geometry.height}}>
          {!pinned && <div style={{position:"absolute",left:geometry.originX,top:geometry.originY}}>{target}</div>}
          <div className="builder-branch-list" ref={branchList}>
          {groups.filter(g=>!removal.hiddenIds.has(g.uid)).map(g=><div className="builder-root builder-group" key={g.uid} style={nodeStyle(g.uid)}>
            {card(groupFocus(g),open.has(g.uid),()=>{inspect(groupFocus(g));toggle(g.uid);})}
            {open.has(g.uid) && <ul className="builder-branches">{g.members.map(f=>{
              const child={...fileFocus(f),id:g.uid+":"+identity(f)};
              return removal.hiddenIds.has(child.id)?null:<li key={child.id} style={nodeStyle(child.id)}>{card(child,false,()=>inspect(child))}</li>;
            })}</ul>}
          </div>)}
          {mode === "Taxonomy" && <p className="builder-note">Topics use indexed headings. Files without headings appear under their source folders.</p>}
          {initial ? <p role="status">Loading catalog…</p> : !visible.length ? <p>No matching knowledge bases.</p> : null}
          <details open={resultsOpen}><summary onClick={e=>{e.preventDefault();setResultsOpen(value=>!value);}}>Knowledge bases ({visible.length})</summary>
          <button className="btn" disabled={!mutable || !visible.length} onClick={()=>void addAllResults()}>Add all results</button>
          {visible.map(kb => {
            const id = "kb:" + kb.id;
            const loaded = catalogs[kb.id];
            const connected = files.filter(f => f.origin === kb.id);
            const node: Focus = { id, kb: kb.id, name: kb.name, selector:{type:"kb",kb:kb.id}, description: [kb.kind === "configured" ? "Configured knowledge base" : kb.kind === "short" ? "Short-lived knowledge base" : "Long-lived knowledge base", kb.description].filter(Boolean).join(" · "), kind: "kb",
              files: loaded ? loaded.map(doc => ({ ...doc, origin: kb.id })) : connected };
            const expanded = open.has(id);
            const waiting = mode === "Taxonomy" && loaded?.length && !loaded[0].taxonomy;
            return <div className="builder-root" key={kb.id} style={nodeStyle(id)}>
              {card(node, expanded, () => void expandBase(kb, node), catalogs[kb.id]?.length ?? kb.documents)}
              <button className="btn" disabled={!mutable} draggable={mutable} aria-label={"Drag " + kb.name + " to draft"} title="Drag this knowledge base to the draft"
                onClick={()=>void addBase(kb)} onDragStart={e=>{e.dataTransfer.setData("text/pheasant-kb",kb.id);e.dataTransfer.effectAllowed="copy";}}>⠿ Drag to draft</button>
              <button className="btn" disabled={!mutable} onClick={()=>void addBase(kb)}>Add all files</button>
              {expanded && (waiting ? <p role="status">Loading topics…</p> : trees.get(kb.id)?.size ? children(kb.id, trees.get(kb.id)!, id) : <p>No accessible files.</p>)}
            </div>;
          })}</details>
          </div>
          </div>
        </div>
        {rect && <div className="builder-marquee" style={{left:Math.min(rect.x,rect.x2),top:Math.min(rect.y,rect.y2),width:Math.abs(rect.x2-rect.x),height:Math.abs(rect.y2-rect.y)}}/>}
        {menu && <div className="builder-menu" style={{left:menu.x,top:menu.y}}>
          {menu.node?.kind==="kb" && menu.node.kb!==canvas?.kb && <button onClick={()=>void switchCanvas({kind:"kb",kb:menu.node!.kb})}>Open KB canvas</button>}
          {menu.node && <button onClick={()=>hideNode(menu.node!)} title="Hide this item and keep its draft links">Remove from canvas</button>}
          {menu.node?.files.some(f=>chosen.has(identity(f))) && mutable && <button onClick={()=>change(menu.node!.files,true,menu.node!.selector)}>Unlink from draft</button>}
          {menu.node?.files.length ? <button disabled={!mutable} onClick={()=>collect(menu.node!.files,"manual",menu.node!.name)}>Add selection as group</button>:null}
          <button disabled={!mutable} onClick={()=>{setAskInitialScope("all");setAsk(true);}}>Add from Ask</button>
          <button disabled={!mutable} onClick={()=>setDrawing(true)}>Draw a group</button>
          {!!files.length && <button disabled={!mutable} onClick={()=>collect(files,"manual","Linked files")}>Group linked files</button>}
          {!!menu.node?.files.length && <button onClick={()=>{setQuestionsOpen(true);setMenu(null);}}>What can this answer?</button>}
          <button onClick={()=>setOpen(new Set())}>Collapse all</button>
          <button onClick={view.fit}>Fit to frame</button>
        </div>}
      </section>
      <div className="builder-dock">
        {pinned && target}
        <aside className="builder-inspector" aria-label="Selection details">
          {questionsOpen ? <BuilderQuestions key={focus?.id}
            scope={nodeQuestions ?? draftQuestions}
            selectionScope={nodeQuestions} draftScope={draftQuestions}
            onAsk={question=>{
              const targetFile = {origin:question.origin,id:question.artifact_id,source:question.source,path:question.path};
              inspect(fileFocus(targetFile));
              triggerInlineAsk({
                question: question.question,
                scope: "selection",
                explicitScope: { expression: selectionExpression([targetFile]) },
                label: question.path,
                fileCount: 1,
              });
              setQuestionsOpen(false);
            }}
            onOpenFile={question=>{
              inspect(fileFocus({origin:question.origin,id:question.artifact_id,source:question.source,path:question.path}));
              setQuestionsOpen(false);
            }} close={()=>setQuestionsOpen(false)} /> : <>
          {focus && nodeQuestions && <QuestionChip scope={inDraft ? draftQuestions : nodeQuestions} open={()=>setQuestionsOpen(true)} />}
          {hits && <div><button className="btn" onClick={() => setHits(null)}>Close results</button>
            <h2>{hits.length} results</h2>{hits.map((hit,i) => <article key={i}><strong>{hit.path}</strong><p>{hit.snippet || hit.text}</p></article>)}</div>}
          {hits && <details className="builder-package-matches"><summary>Optional package matches ({packageHits.length+questionPackageHits.length})</summary>
            {packageHits.map((item,i)=><article key={item.package_id+":"+i}><strong>{item.package_id}</strong><small>{item.origin} · {item.source} / {item.path} · revision {item.revision}</small>
              <details><summary>Matching trace</summary><p>{Array.isArray(item.discovery_path)?item.discovery_path.join(" → "):item.discovery_path || "Package match"}</p></details>
              {[...item.passages,...(item.question_passages??[])].map((passage,j)=><details key={passage.chunk_id+":"+j}><summary>{passage.question_id?"Question evidence":"Evidence passage"}</summary><blockquote>{passage.text}</blockquote>
                <small>{passage.chunk_id}{passage.locator?.kind==="text_span"?" · bytes "+passage.locator.start+"–"+passage.locator.end:""}{passage.evidence_revision!=null ? " · revision "+passage.evidence_revision : ""}</small>
                <button className="btn" onClick={()=>inspect(fileFocus({origin:item.origin,id:item.artifact_id,source:item.source,path:item.path}))}>Open evidence file</button></details>)}
            </article>)}
            {questionPackageHits.map((item,i)=><article key={"question:"+item.package_id+":"+i}><strong>{item.package_id}</strong><small>Found via question · {item.origin} · {item.source} / {item.path} · revision {item.revision}</small>
              <details><summary>Matching trace</summary><p>{Array.isArray(item.discovery_path)?item.discovery_path.join(" → "):item.discovery_path || "Question companion match"}</p></details>
              {item.passages.map((passage,j)=><details key={passage.chunk_id+":"+j}><summary>Evidence passage</summary><blockquote>{passage.text}</blockquote>
                <small>{passage.chunk_id}{passage.evidence_revision!=null ? " · revision "+passage.evidence_revision : ""}</small>
                <button className="btn" onClick={()=>inspect(fileFocus({origin:item.origin,id:item.artifact_id,source:item.source,path:item.path}))}>Open evidence file</button></details>)}
            </article>)}
          </details>}
          {!hits && (focus ? <>
            <small>{focus.kind === "kb" ? "Knowledge base" : focus.kind === "topic" ? "Taxonomy" : focus.kind} · {focus.kb}</small>
            <h2>{focus.name}</h2>
            {focus.kind==="group" && mutable && <button className="btn" onClick={()=>{setGroups(prev=>prev.filter(g=>g.uid!==focus.id));setFocus(null);}}>Ungroup and keep links</button>}
            {focus.description && <p>{focus.description}</p>}
            <p>{plural(focus.files.length)} selected · {focus.files.filter(f=>chosen.has(identity(f))).length} linked to the draft</p>
            <details><summary>Provenance</summary><p>Each file retains its original knowledge base, source and path when the new KB is built.</p>{focus.files.map(f=><details key={identity(f)}><summary>{f.path}</summary><p>Knowledge base: {f.origin} · Source: {f.source}</p><p>Groups: {groups.filter(g=>g.members.some(member=>identity(member)===identity(f))).map(g=>g.name).join(", ") || "None"}</p><button className="btn" onClick={()=>inspect(fileFocus(f))}>Inspect file</button></details>)}</details>
            {!focus.file && <div><button className="btn" onClick={()=>{
              const counts = new Map<string,number>();
              for(const file of focus.files) counts.set(file.source,(counts.get(file.source) ?? 0)+1);
              const top = [...counts].sort((a,b)=>b[1]-a[1]).slice(0,3).map(([source,count])=>`${source} (${count})`).join(", ");
              const examples = focus.files.slice(0,3).map(f=>f.path).join(", ");
              const baseCount = new Set(focus.files.map(f=>f.origin)).size;
              setSelectionSummary(`${plural(focus.files.length)} from ${counts.size} ${counts.size === 1 ? "source" : "sources"} across ${baseCount} ${baseCount === 1 ? "knowledge base" : "knowledge bases"}; ${focus.files.filter(f=>chosen.has(identity(f))).length} linked. ${top ? `Top sources: ${top}. ` : ""}${examples ? `Example files: ${examples}.` : "Expand this item to load its files."}`);
            }}>Summarize selection</button>{selectionSummary && <p>{selectionSummary}</p>}</div>}
            {focus.file && previewKey && <div className="builder-summary">
              {summary?.text ? <p>{summary.text}</p> : <>
                <button className="btn" disabled={!!summary && !summary.error} onClick={()=>void summarize(focus.file!,previewKey)}>
                  {summary && !summary.error ? "Summarizing…" : "Generate summary"}</button>
                {summary?.error && <p role="alert">{summary.error}</p>}</>}
            </div>}
            {focus.file && groups.filter(g=>g.members.some(f=>identity(f)===identity(focus.file!))).map(g=>
              <small key={g.uid}>{g.name} · {g.kind} · {g.query} · {g.scope}</small>)}
            {focus.file && <p className="builder-path">{focus.file.source} / {focus.file.path}</p>}
            {focus.file && <BuilderCompanionHistory artifactId={focus.file.id} origin={focus.file.origin} scope={saved ? {composition_id:saved} : {expression:selectionExpression([focus.file])}} />}
            {mutable && focus.files.length > 0 && <button className="btn" onClick={() => change(focus.files, !!included,focus.selector)}>
              {included ? "Remove " : "Connect "}{plural(focus.files.length)}</button>}
            {focus.file ? <pre aria-label="File preview">{preview}</pre> :
              <p>{plural(focus.files.length)} in this selection. Each file is included once, even when it appears under several topics.</p>}
          </> : <><small>Inspector</small><h2>Explore the catalog</h2>
            <p>Open a KB, then expand a source, folder or topic. Select a file to read it before connecting it.</p></>)}
          </>}
        </aside>
      </div>
    </div>
  </div>;
}
