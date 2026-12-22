import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button, Select, TextInput } from "../components/form";
import { canvasRequest, currentPositions, stampLayout, useBuilderCanvas, type CanvasRef, type Layout } from "./useBuilderCanvas";
import { Link, useSearchParams } from "react-router-dom";
import { downloadQuestionExport, onApiAuthChanged, onApiAuthRequired, request } from "../api/client";
import { knowledgeBases, type KnowledgeBaseEntry } from "../api/knowledgeBases";
import { addTaxonomy, loadCatalog, previewFile, type CatalogFile } from "../api/builderCatalog";
import { catalogTree, identity, reviewDrift, selectionExpression, type Branch, type Member, type LiveSelector, type SelectionRule } from "./builderTree";
import "./knowledgeBuilder.css";
import { BuilderAsk, exact, recoverGroups, type Group, type Tag } from "./BuilderAsk";
import { useCanvasRemoval } from "./canvasRemoval";
import { useBuilderViewport } from "./builderViewport";
import { canvasGeometry, routeCanvasLink } from "./builderCanvasGeometry";
import { CARD_HEIGHT, CARD_WIDTH, LEVEL_GAP, boundsOf, fitPlan, tidyLayout, type LayoutNode } from "./builderLayout";
import { draftLink, orthogonalPath, treeLinks } from "./builderLinkPaths";
import { BuilderLinks, type DrawnLink } from "./builderLinks";
import { BuilderOverview } from "./BuilderOverview";
import { BuilderRail } from "./BuilderRail";
import { BuilderCard, Glyph, type CardApi, type CardNode } from "./BuilderCard";
import { BuilderQuestions, QuestionChip } from "./BuilderQuestions";
import { BuilderCompanionHistory } from "./BuilderCompanionHistory";
import { unionPlan, unionRequest } from "./builderUnion";
import { usePermissions } from "../state/permissions";
import { BuilderTopBar, type ExternalAskRequest } from "./BuilderTopBar";

type Focus = CardNode;
type Scope = { id: string; revision: number };
type DocumentSet = { documents: Record<string, (Member & { groups?:Tag[] })[]> };
type PackageQuestionHit = { package_id:string; artifact_id:string; origin:string; source:string; path:string; revision:string|number; discovery_path:string|string[]; passages:{chunk_id:string;text:string;question_id?:string;evidence_revision?:number;locator?:{kind?:string;start?:number;end?:number}}[]; question_passages?:{chunk_id:string;text:string;question_id?:string;evidence_revision?:number;locator?:{kind?:string;start?:number;end?:number}}[] };
type Review = { plan_id: string; token: string; body: Record<string, unknown>; files: (Member & { groups?:Tag[] })[]; missing:Member[] };
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const post = <T,>(path: string, body: unknown) => request<T>(path, { ...unbound, method: "POST", body: JSON.stringify(body) });
const plural = (n: number) => n.toLocaleString() + (n === 1 ? " file" : " files");
const message = (e: unknown) => e instanceof Error ? e.message : "Unable to load this selection.";
const order = (a: Branch, b: Branch) => Number(!!a.file) - Number(!!b.file) || a.label.localeCompare(b.label, undefined, { numeric: true });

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
  const source=params.get("source"), folder=params.get("folder");
  const canvas:CanvasRef|null=kb?{kind:"kb",kb}:built?{kind:"built",kb:built}:null;
  const seed=kb&&source&&folder?{kb,source,folder}:null;
  const union=canvas?[]:unionRequest(params.get("union"));
  return <BuilderSession key={JSON.stringify([version,canvas,seed])} canvas={canvas} seed={seed} union={union}
    settleUnion={()=>setParams(current=>{const next=new URLSearchParams(current);next.delete("union");return next;},{replace:true})}
    navigate={next=>setParams(next?{[next.kind]:next.kb}:{})} />;
}

function BuilderSession({canvas,navigate,seed,union,settleUnion}:{union:string[];settleUnion:()=>void;canvas:CanvasRef|null;navigate:(next:CanvasRef|null)=>void;seed:{kb:string;source:string;folder:string}|null}) {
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
  const [positions, setPositions] = useState<Record<string, {x:number;y:number}>>({});
  const nodeDrag = useRef<{id:string;pointer:number;x:number;y:number;left:number;top:number;moved:boolean}|null>(null);
  const suppressNodeClick = useRef(false);
  const board = useRef<HTMLDivElement>(null);
  const destination = useRef<HTMLDivElement>(null);
  const view = useBuilderViewport();
  const catalog = view.viewportRef;
  const [pinned,setPinned] = useState(false);
  const [manualPosition,setTargetPosition] = useState<{x:number;y:number}|null>(null);
  const [canvasMargin,setCanvasMargin] = useState(640);
  const [targetHeight,setTargetHeight] = useState(400);
  const [depthLimit,setDepthLimit] = useState<number|null>(null);
  const [win,setWin] = useState({left:0,top:0,width:1600,height:1200});
  useLayoutEffect(()=>{
    const v=catalog.current;
    if(!v)return;
    const grid=200;
    const read=()=>{
      const next={left:Math.floor(v.scrollLeft/grid)*grid,top:Math.floor(v.scrollTop/grid)*grid,width:v.clientWidth||1600,height:v.clientHeight||1200};
      setWin(p=>p.left===next.left&&p.top===next.top&&p.width===next.width&&p.height===next.height?p:next);
    };
    read();
    v.addEventListener("scroll",read);
    const observer=typeof ResizeObserver==="undefined"?null:new ResizeObserver(read);
    observer?.observe(v);
    return ()=>{v.removeEventListener("scroll",read);observer?.disconnect();};
  },[]);
  const origin = useRef<{x:number;y:number}|null>(null);
  const fittedInitialView = useRef(false);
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
    const target=destination.current;
    if(!target)return;
    const measure=()=>setTargetHeight(target.offsetHeight);
    const observer=new ResizeObserver(measure);
    observer.observe(target);measure();
    return ()=>observer.disconnect();
  },[pinned,locked]);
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
    function escape(e:KeyboardEvent){
      if(e.key==="Escape" && e.target instanceof HTMLElement && e.target.closest(".builder-topbar")){
        const field=e.target instanceof HTMLInputElement ? e.target : null;
        if(field && field.value){setBarQuery("");}else{e.target.blur();}
        return;
      }
      if(e.key==="Escape"){dismiss(true);setDrawing(false);setRect(null);setAsk(false);setQuestionsOpen(false);setFocus(null);focused.current="";setHits(null);}}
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
    positions:stampLayout(positions),target:manualPosition,pinned,mode,expanded:[...open],hidden:[...removal.hiddenIds],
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
    setPositions(currentPositions(data?.positions));setTargetPosition(data?.target??null);
    setPinned(data?.pinned??false);setMode(data?.mode??"Folders");
    removal.setHiddenIds(new Set(data?.hidden??[]));
    const ids=Array.from(expanded).filter(k=>k.startsWith("kb:")).map(k=>k.slice(3));
    await Promise.all(ids.map(async id=>{
      try { const docs=await loadCatalog(id);setCatalogs(prev=>({...prev,[id]:docs})); }
      catch {expanded.delete("kb:"+id);}
    }));
    setOpen(expanded);
  },false);
  async function switchCanvas(next:CanvasRef|null) {
    if(await persistence.flush())navigate(next);
  }
  const mutable = persistence.ready && !busy && !saved && !review;
  const seedRef = useRef(seed);
  useEffect(() => {
    const target = seedRef.current;
    if (!target || !mutable) return;
    const docs = catalogs[target.kb];
    if (!docs) {
      void loadCatalog(target.kb).then(
        (loaded) => setCatalogs(prev => ({ ...prev, [target.kb]: loaded })),
        (e) => { seedRef.current = null; setError(message(e)); },
      );
      return;
    }
    seedRef.current = null;
    const prefix = `${target.folder}/`;
    const members: Member[] = docs
      .filter(doc => doc.source === target.source && doc.path.startsWith(prefix))
      .map(doc => ({ ...doc, origin: target.kb }));
    if (!members.length) { setError("That folder has no documents in this knowledge base."); return; }
    change(members, false, { type: "folder", kb: target.kb, source: target.source, folder: target.folder });
  }, [catalogs, mutable]);
  const origins = new Set(files.map(f => f.origin));
  const input = filter.trim().toLocaleLowerCase();
  const visible = bases.filter(k=>!canvas || (built?origins.has(k.id):k.id===canvas.kb)).filter(k=>!removal.hiddenIds.has("kb:"+k.id)).filter(k => !input || [k.id, k.name, k.description].join(" ").toLocaleLowerCase().includes(input));
  type Act = {type:"branch";file:boolean} | {type:"more";parent:string;page:number} | {type:"group";uid:string} | {type:"member"} | {type:"kb";kb:KnowledgeBaseEntry};
  type Entry = { node: Focus; expanded: boolean; act: Act; count?: number; more?: boolean };
  function activate(entry: Entry) {
    const {act,node}=entry;
    if(act.type==="kb"){void expandBase(act.kb,node);return;}
    if(act.type==="more"){const {parent,page}=act;setPages(p=>({...p,[parent]:page+30}));return;}
    inspect(node);
    if((act.type==="branch" && !act.file) || act.type==="group")toggle(node.id);
  }
  const visibleKey = visible.map(k=>k.id+":"+k.documents).join(",");
  const {entries, forest, tree} = useMemo(() => {
  const entries = new Map<string, Entry>();
  function branchForest(kb: string, group: Map<string, Branch>, parent: string): LayoutNode[] {
    const nodes = Array.from(group.values()).filter(b=>!removal.hiddenIds.has(b.key)).sort(order);
    const page = pages[parent] || 30;
    const out: LayoutNode[] = nodes.slice(0, page).map(branch => {
      const node: Focus = { id: branch.key, name: branch.kind === "source" && branch.label.startsWith(kb + "~") ? branch.label.slice(kb.length + 1) : branch.label, kind: branch.kind, kb, files: Array.from(branch.files.values()),
        file: branch.file, selector:branch.selector, description: branch.file?.description ?? (branch.kind === "topic" ?
          "This topic links the whole files in its branch, including those under nested headings." : undefined) };
      const expanded = open.has(branch.key);
      entries.set(branch.key, { node, expanded, act: {type:"branch",file:!!branch.file} });
      return { id: branch.key, children: expanded && !branch.file ? branchForest(kb, branch.children, branch.key) : [] };
    });
    if (nodes.length > page) {
      const id = parent + ":more";
      entries.set(id, { node: { id, name: "Show more (" + (nodes.length - page) + ")", kind: "more", kb, files: [] }, expanded: false, more: true,
        act: {type:"more",parent,page} });
      out.push({ id, children: [] });
    }
    return out;
  }
  const forest: LayoutNode[] = [];
  for (const g of groups) {
    if (removal.hiddenIds.has(g.uid)) continue;
    const node = groupFocus(g);
    entries.set(g.uid, { node, expanded: open.has(g.uid), act: {type:"group",uid:g.uid} });
    const members: LayoutNode[] = [];
    if (open.has(g.uid)) for (const f of g.members) {
      const child = { ...fileFocus(f), id: g.uid + ":" + identity(f) };
      if (removal.hiddenIds.has(child.id)) continue;
      entries.set(child.id, { node: child, expanded: false, act: {type:"member"} });
      members.push({ id: child.id, children: [] });
    }
    forest.push({ id: g.uid, children: members });
  }
  for (const kb of visible) {
    const id = "kb:" + kb.id;
    const loaded = catalogs[kb.id];
    const node: Focus = { id, kb: kb.id, name: kb.name, selector:{type:"kb",kb:kb.id}, description: [kb.kind === "configured" ? "Configured knowledge base" : kb.kind === "short" ? "Short-lived knowledge base" : "Long-lived knowledge base", kb.description].filter(Boolean).join(" · "), kind: "kb",
      files: loaded ? loaded.map(doc => ({ ...doc, origin: kb.id })) : files.filter(f => f.origin === kb.id) };
    const expanded = open.has(id);
    const waiting = mode === "Taxonomy" && !!loaded?.length && !loaded[0].taxonomy;
    entries.set(id, { node, expanded, act: {type:"kb",kb}, count: loaded?.length ?? kb.documents });
    const tree = trees.get(kb.id);
    forest.push({ id, children: expanded && !waiting && tree?.size ? branchForest(kb.id, tree, id) : [] });
  }
  return { entries, forest, tree: tidyLayout(forest, depthLimit) };
  }, [groups, removal.hiddenIds, open, pages, visibleKey, catalogs, files, mode, trees, depthLimit]);
  const place = (card: { id: string; x: number; y: number }) => ({ x: card.x + (positions[card.id]?.x ?? 0), y: card.y + (positions[card.id]?.y ?? 0) });
  const {placed, treeBounds, extent, kids} = useMemo(() => {
    const placed = tree.cards.map(card => ({ card, at: place(card) }));
    const kids = new Map<string, typeof placed>();
    for (const p of placed) if (p.card.parent) { const list = kids.get(p.card.parent) ?? []; list.push(p); kids.set(p.card.parent, list); }
    const treeBounds = boundsOf(placed.map(p => p.at));
    const extent: Record<string, { x: number; y: number }> = placed.length ? { a: { x: treeBounds.x, y: treeBounds.y }, b: { x: treeBounds.x + treeBounds.width - 365, y: treeBounds.y + treeBounds.height - 110 } } : {};
    return { placed, treeBounds, extent, kids };
  }, [tree, positions]);
  const targetPosition = manualPosition ?? {x:Math.max(465,treeBounds.x+treeBounds.width+78),y:12};
  const geometry = canvasGeometry(extent, targetPosition, {width:CARD_WIDTH,height:CARD_HEIGHT,targetHeight},canvasMargin);
  const selectedCount = useMemo(() => new Map<string, number>(), [entries, chosen]);
  const selectedOf = (node: Focus) => {
    let n = selectedCount.get(node.id);
    if (n === undefined) { n = 0; for (const file of node.files) if (chosen.has(identity(file))) n++; selectedCount.set(node.id, n); }
    return n;
  };
  const margin = 600;
  const sight = { left: win.left / view.scale - geometry.originX - margin, top: win.top / view.scale - geometry.originY - margin,
    right: (win.left + win.width) / view.scale - geometry.originX + margin, bottom: (win.top + win.height) / view.scale - geometry.originY + margin };
  const seen = (at: { x: number; y: number }) => at.x + CARD_WIDTH >= sight.left && at.x <= sight.right && at.y + CARD_HEIGHT >= sight.top && at.y <= sight.bottom;
  const shown = placed.filter(p => seen(p.at) || p.card.id === focus?.id);
  const shownIds = new Set(shown.map(p => p.card.id));
  const links: DrawnLink[] = [];
  for (const p of placed) {
    const list = kids.get(p.card.id);
    if (!list) continue;
    if (!shownIds.has(p.card.id) && !list.some(child => shownIds.has(child.card.id))) continue;
    const box = { ...p.at, width: CARD_WIDTH, height: CARD_HEIGHT };
    for (const segment of treeLinks(box, list.map(child => ({ key: child.card.id, box: { ...child.at, width: CARD_WIDTH, height: CARD_HEIGHT },
      excluded: !selectedOf(entries.get(child.card.id)!.node) })), LEVEL_GAP)) {
      if (segment.key !== "stem" && segment.key !== "trunk" && !shownIds.has(p.card.id) && !shownIds.has(segment.key)) continue;
      links.push({ ...segment, key: p.card.id + "|" + segment.key });
    }
  }
  if (!pinned) {
    const linked = placed.filter(p => { const e = entries.get(p.card.id)!; return selectedOf(e.node) > 0 && (!e.expanded || !!e.node.file); });
    const laneHeight = Math.max(24, targetHeight - 110);
    linked.forEach((p, index) => {
      const reversed = targetPosition.x + 300 < p.at.x;
      const start = { x: reversed ? p.at.x : p.at.x + CARD_WIDTH, y: p.at.y + CARD_HEIGHT / 2 };
      const finish = { x: reversed ? targetPosition.x + 300 : targetPosition.x, y: targetPosition.y + 55 + laneHeight * (index + 1) / (linked.length + 1) };
      let route: string | undefined;
      if (linked.length <= 40) {
        const left = Math.min(start.x, finish.x), right = Math.max(start.x, finish.x), top = Math.min(start.y, finish.y) - CARD_HEIGHT, bottom = Math.max(start.y, finish.y) + CARD_HEIGHT;
        const obstacles = placed.filter(o => o !== p && o.at.x < right && o.at.x + CARD_WIDTH > left && o.at.y < bottom && o.at.y + CARD_HEIGHT > top)
          .map(o => DOMRect.fromRect({ x: o.at.x, y: o.at.y, width: CARD_WIDTH, height: CARD_HEIGHT }));
        route = routeCanvasLink(start, finish, obstacles);
      }
      links.push({ key: "draft|" + p.card.id, d: draftLink(start, finish, route), kind: "draft" });
    });
  }
  function fitCanvas() {
    const room = view.available();
    const plan = fitPlan(forest, room, l => boundsOf(l.cards.map(place)));
    setDepthLimit(plan.limit);
    const bounds = boundsOf(plan.layout.cards.map(place));
    view.fitRect({ x: bounds.x + geometry.originX, y: bounds.y + geometry.originY, width: bounds.width, height: bounds.height }, plan.zoom);
  }
  const [fitRequest, setFitRequest] = useState(0);
  const requestFit = () => setFitRequest(n => n + 1);
  useLayoutEffect(() => { if (fitRequest) fitCanvas(); }, [fitRequest]);
  useLayoutEffect(()=>{
    const viewport=catalog.current;
    const previous=origin.current;
    if(viewport){
      if(previous){
        viewport.scrollLeft+=(geometry.originX-previous.x)*view.scale;
        viewport.scrollTop+=(geometry.originY-previous.y)*view.scale;
      }else{
        viewport.scrollLeft=Math.max(0,geometry.originX*view.scale-20);
        viewport.scrollTop=Math.max(0,geometry.originY*view.scale-20);
      }
    }
    origin.current={x:geometry.originX,y:geometry.originY};
  },[geometry.originX,geometry.originY,view.scale]);
  useLayoutEffect(()=>{
    if(fittedInitialView.current || initial || !persistence.ready || !catalog.current)return;
    const frame=requestAnimationFrame(()=>{
      const room=view.available();
      if(treeBounds.width*view.scale>room.width || treeBounds.height*view.scale>room.height)requestFit();
      fittedInitialView.current=true;
    });
    return ()=>cancelAnimationFrame(frame);
  },[initial,persistence.ready,tree.width,tree.height]);
  const [dockLinks,setDockLinks] = useState<DrawnLink[]>([]);
  const [,setDockTick] = useState(0);
  useEffect(()=>{
    const v=catalog.current, dock=board.current?.querySelector(".builder-dock");
    if(!pinned || !v)return;
    let frame=0;
    const on=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(()=>setDockTick(t=>t+1));};
    v.addEventListener("scroll",on);dock?.addEventListener("scroll",on);window.addEventListener("resize",on);
    return ()=>{cancelAnimationFrame(frame);v.removeEventListener("scroll",on);dock?.removeEventListener("scroll",on);window.removeEventListener("resize",on);};
  },[pinned]);
  useLayoutEffect(()=>{
    const surface=board.current, target=destination.current, viewport=catalog.current;
    if(!pinned || !surface || !target || !viewport){setDockLinks(prev=>prev.length?[]:prev);return;}
    const root=surface.getBoundingClientRect(), end=target.getBoundingClientRect(), clip=viewport.getBoundingClientRect();
    const cards=Array.from(viewport.querySelectorAll<HTMLElement>(".builder-card[data-linked='true']"));
    const laneHeight=Math.max(24,end.height-110);
    const next:DrawnLink[]=[];
    cards.forEach((card,index)=>{
      const box=card.getBoundingClientRect(), y=box.top+box.height/2;
      if(y<clip.top || y>clip.bottom || box.right<clip.left || box.left>clip.right)return;
      const start={x:Math.min(box.right,clip.right)-root.left,y:y-root.top};
      const finish={x:end.left-root.left,y:end.top+55+laneHeight*(index+1)/(cards.length+1)-root.top};
      next.push({key:"dock|"+(card.dataset.cardId??index),d:draftLink(start,finish),kind:"draft"});
    });
    setDockLinks(prev=>prev.length===next.length && prev.every((l,i)=>l.d===next[i].d)?prev:next);
  });
  useEffect(()=>{
    function find(e:KeyboardEvent){
      if(!(e.ctrlKey||e.metaKey) || e.key.toLowerCase()!=="k")return;
      const input=document.querySelector<HTMLInputElement>(".builder-header .builder-topbar input");
      if(!input)return;
      e.preventDefault();e.stopImmediatePropagation();
      input.focus();input.select();
    }
    window.addEventListener("keydown",find,true);
    return ()=>window.removeEventListener("keydown",find,true);
  },[]);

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
    setDepthLimit(null);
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
  async function addUnion(wanted: KnowledgeBaseEntry[]) {
    if (!mutable) return;
    settleUnion();
    try {
      const loaded = await Promise.all(wanted.map(async kb => ({kb, docs: catalogs[kb.id] ?? await loadCatalog(kb.id)})));
      setCatalogs(prev => ({...prev, ...Object.fromEntries(loaded.map(({kb, docs})=>[kb.id, docs]))}));
      for(const {kb,docs} of loaded) change(docs.map(doc=>({...doc,origin:kb.id})),false,{type:"kb",kb:kb.id});
    } catch(e) { setError(message(e)); }
  }
  const asked = unionPlan(union, bases.map(kb=>kb.id), rules);
  const draftHasWork = files.length>0 || groups.length>0 || rules.length>0 || !!name;
  const unionReady = union.length>0 && mutable && !initial;
  const askedBases = bases.filter(kb=>asked.add.includes(kb.id));
  const unionStarted = useRef(false);
  useEffect(() => {
    if (!unionReady || unionStarted.current) return;
    if (!askedBases.length) { settleUnion(); if(asked.unavailable)setError("None of those knowledge bases can be opened here."); return; }
    if (draftHasWork) return;
    unionStarted.current = true;
    void addUnion(askedBases);
  }, [unionReady]);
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
  const cardApi = useRef<CardApi>(null as unknown as CardApi);
  (cardApi as { current: CardApi }).current = {
    hold: node => removal.removalHandlers(node),
    register: (el, node) => { nodes.current.set(el, node); },
    nodeDown: (e, node) => { if(e.button!==0 || drawing)return;e.stopPropagation();e.currentTarget.setPointerCapture(e.pointerId);const pos=positions[node.id] ?? {x:0,y:0};nodeDrag.current={id:node.id,pointer:e.pointerId,x:e.clientX,y:e.clientY,left:pos.x,top:pos.y,moved:false}; },
    nodeMove: e => { const d=nodeDrag.current, world=view.worldRef.current;if(!d || d.pointer!==e.pointerId || !world)return;const dx=e.clientX-d.x,dy=e.clientY-d.y;if(!d.moved && Math.hypot(dx,dy)<10)return;d.moved=true;const bounds=world.getBoundingClientRect(), scale=bounds.width/world.offsetWidth || 1;
      setPositions(prev=>({...prev,[d.id]:{x:d.left+dx/scale,y:d.top+dy/scale}})); },
    nodeUp: e => { if(nodeDrag.current?.pointer===e.pointerId){suppressNodeClick.current=nodeDrag.current.moved;nodeDrag.current=null;} },
    nodeCancel: () => { nodeDrag.current=null; },
    nodeClickCapture: e => { if(suppressNodeClick.current){suppressNodeClick.current=false;e.preventDefault();e.stopPropagation();} },
    click: id => { const entry=entries.get(id); if(entry)activate(entry); },
    portDown: (e, node, all) => {
      if (e.button !== 0 || all || !board.current) return;
      const rect = board.current.getBoundingClientRect();
      e.currentTarget.setPointerCapture(e.pointerId);
      const x = e.clientX - rect.left, y = e.clientY - rect.top;
      setDrag({ x, y, toX: x, toY: y, node });
    },
    portMove: e => {
      if (!drag || !board.current) return;
      const rect = board.current.getBoundingClientRect();
      setDrag({ ...drag, toX: e.clientX - rect.left, toY: e.clientY - rect.top });
    },
    portCancel: () => setDrag(null),
    portUp: e => {
      const box = destination.current?.getBoundingClientRect();
      if (drag && box && e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom) {
        if (focused.current !== drag.node.id) inspect(drag.node);
        change(drag.node.files,false,drag.node.selector);
      }
      setDrag(null);
    },
    portClick: (e, node, all) => {
      const rect = e.currentTarget.getBoundingClientRect();
      if (e.detail && (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom)) return;
      if (focused.current !== node.id) inspect(node);
      change(node.files, all,node.selector);
    },
    question: node => { if(focused.current!==node.id)inspect(node);setQuestionsOpen(true); },
    showHidden: () => setDepthLimit(null),
  };
  if (locked) return <div className="page"><h1>Knowledge Builder</h1><p>Sign in to view your catalog.</p></div>;
  const displayed = review?.files || files;
  const included = focus && focus.files.length > 0 && focus.files.every(f => chosen.has(identity(f)));
  const target = <div className={"builder-target" + (drag ? " accepting" : "") + (!pinned ? " floating" : "")} ref={destination}
      onDragOver={e=>{if(mutable)e.preventDefault();}}
      onDrop={e=>{e.preventDefault(); const id=e.dataTransfer.getData("text/pheasant-kb"); const found=bases.find(k=>k.id===id); if(found)void addBase(found);}}
      style={!pinned ? {left:targetPosition.x,top:targetPosition.y} : undefined}>
          <div className="builder-target-controls">
            {!pinned && <Button variant="plain" className="builder-target-handle" aria-label="Move knowledge base" title="Drag to move" onPointerDown={e=>{
              if(e.button!==0)return; e.stopPropagation(); e.currentTarget.setPointerCapture(e.pointerId);
              targetDrag.current={pointer:e.pointerId,x:e.clientX,y:e.clientY,left:targetPosition.x,top:targetPosition.y};
            }} onPointerMove={e=>{
              const d=targetDrag.current, world=view.worldRef.current;
              if(!d || d.pointer!==e.pointerId || !world)return;
              const scale=world.getBoundingClientRect().width / world.offsetWidth || 1;
              setTargetPosition({x:d.left+(e.clientX-d.x)/scale,y:d.top+(e.clientY-d.y)/scale});
            }} onPointerUp={()=>{targetDrag.current=null;}} onPointerCancel={()=>{targetDrag.current=null;}}>⠿ Move</Button>}
            <Button onClick={()=>setPinned(!pinned)}>{pinned ? "Unpin to canvas" : "Pin to dock"}</Button>
          </div>
          <small><Glyph kind="kb" /> {saved ? "Composed knowledge base" : review ? "Review selection" : "New knowledge base"}</small>
          {saved ? <h2>{saved}</h2> : <TextInput plain aria-label="Knowledge base name" placeholder="Name your knowledge base" maxLength={128} disabled={!mutable}
            value={name} onChange={e => setName(e.target.value)} />}
          <Button variant="plain" className="builder-count" onClick={() => setShowFiles(!showFiles)} aria-expanded={showFiles}>
            {plural(displayed.length)} from {new Set(displayed.map(f=>f.origin)).size} {new Set(displayed.map(f=>f.origin)).size === 1 ? "KB" : "KBs"} {showFiles ? "⌃" : "⌄"}
          </Button>
          {showFiles && <div className="builder-members">{displayed.map(doc => <div key={identity(doc)}>
            <Button variant="plain" onClick={() => inspect({id:identity(doc), file:doc, files:[doc], name:doc.path, kind:"file", kb:doc.origin})}>
              <strong>{doc.path}</strong><small>{doc.origin} / {doc.source}</small>
            </Button>
            {mutable && <Button variant="plain" aria-label={"Remove " + doc.path} onClick={() => change([doc], true)}>×</Button>}
          </div>)}</div>}
          {!!unavailable.length && <div role="status"><p>These selections are no longer available at their original locations:</p>
            <div className="builder-members">{unavailable.map(f => <div key={identity(f)}><div style={{padding:"8px 10px",minWidth:0}}><strong>{f.path}</strong><small>{f.origin} / {f.source}</small></div></div>)}</div>
            <Button disabled={!!busy} onClick={() => { change(unavailable, true); }}>Remove unavailable files</Button>
            <p>After removing them, review the selection again before building.</p></div>}
          {access && <p>{access}</p>}
          {!saved && !review && <><p>Connect files with + or drag a connector here. Connected knowledge bases, sources, folders and topics include future matching files; individual files and groups stay fixed. {shared ? "Anyone using this shared token can open and edit these builds." : "The private KB follows source permissions."}</p>
            <Button variant="plain" className="builder-primary" disabled={!!access || !!busy || !files.length || !name.trim() || scopes.some(s => s.id === name.trim())} onClick={plan}>Review files</Button>
            {scopes.some(s => s.id === name.trim()) && <p>This name is already in use.</p>}</>}
          {review && <><p>These are the files available now. {review.files.filter(f=>!chosen.has(identity(f))).length > 0 && `${plural(review.files.filter(f=>!chosen.has(identity(f))).length)} added since the draft was selected. `}{review.missing.length > 0 && `${plural(review.missing.length)} no longer match the live selection. `}Connected knowledge bases, sources, folders and topics continue to include new matching files. Individual files and groups stay fixed.</p>
            <div className="builder-actions"><Button disabled={!!busy} onClick={() => setReview(null)}>Back</Button>
            <Button variant="plain" className="builder-primary" disabled={!!busy} onClick={apply}>Build KB</Button></div></>}
          {saved && <><div className="builder-actions"><Button disabled={!!busy} onClick={() => {
            const revision=scopes.find(s=>s.id===saved)?.revision;
            setGroups(prev=>[{uid:crypto.randomUUID(),name:saved,kind:"parent",query:"",scope:"Built KB · revision "+revision,members:files},...prev]);
            setExplicit(new Map(files.map(file=>[identity(file),file])));setRules([]);
            setName(""); setSaved(""); setQuery(""); setHits(null);
          }}>Use as a starting point</Button></div>
          <form onSubmit={e => { e.preventDefault(); if (query.trim() && !busy) search(); }}>
            <TextInput plain aria-label="Search this KB" value={query} placeholder="Search or ask this KB" onChange={e => setQuery(e.target.value)} />
            <div className="builder-actions">
              <Button variant="plain" type="submit" className="builder-primary" disabled={!query.trim() || !!busy}>Search</Button>
              <Button disabled={!query.trim() || !!busy} onClick={() => triggerInlineAsk({
                question: query.trim(),
                scope: "draft",
                explicitScope: { composition_id: saved },
                label: saved,
                fileCount: files.length || 1,
              })}>Ask</Button>
            </div>
          </form></>}
          {saved && can("security.manage") && <details className="builder-question-export">
            <summary>Export question package</summary>
            <p>Choose a purpose to create and download an authorized package.</p>
            <div className="builder-actions">{(["okf","training","evaluation"] as const).map(purpose=><Button key={purpose} disabled={!!exportBusy} onClick={()=>void exportQuestions(purpose)}>{exportBusy===purpose ? "Preparing…" : "Download "+purpose}</Button>)}</div>
            {exportError && <p role="alert">{exportError}</p>}
          </details>}
          {busy && <p role="status">{busy}</p>}
        </div>;
  return <div className="knowledge-builder">
    <header className="builder-header">
      <h1>Knowledge Builder</h1>
      <Select plain aria-label="Knowledge base canvas" disabled={!!busy || !persistence.ready} value={canvas?.kind==="kb"?canvas.kb:""} onChange={e=>void switchCanvas(e.target.value?{kind:"kb",kb:e.target.value}:null)}>
        <option value="">{built?"Source canvases":"All KBs · catalog"}</option>
        {bases.map(k=><option key={k.id} value={k.id}>{k.name} · {k.kind === "configured" ? "Configured" : k.kind === "short" ? "Short-lived" : "Long-lived"}</option>)}
      </Select>
      <Select plain aria-label="Open a composed knowledge base" disabled={!!busy || !persistence.ready} value={saved} onChange={e => {if(e.target.value)void switchCanvas({kind:"built",kb:e.target.value});}}>
        <option value="">Open a built KB</option>
        {scopes.map(s => <option key={s.id} value={s.id}>{s.id}</option>)}
      </Select>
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
      <kbd className="builder-shortcut" title="Focus Find or ask">Ctrl K</kbd>
      <small role="status" title={persistence.status}>{persistence.status} · {canvas ? "Canvas" : "Catalog draft"}{shared ? " · Shared token" : ""}</small>
      <Button disabled={!persistence.ready || !!busy} onClick={()=>void persistence.flush()}>Save now</Button>
      <Button disabled={!!busy} onClick={() => {
        if(built){void switchCanvas(null);return;}
        if ((!files.length && !groups.length && !name) || window.confirm("Clear this draft and start a new knowledge base?")) reset();
      }}>New KB</Button>
    </header>
    {persistence.failure && <div className="builder-error" role="alert">{persistence.failure} <Button variant="plain" onClick={()=>window.location.reload()}>Reload canvas</Button> <Button variant="plain" onClick={()=>navigate(null)}>Return to catalog</Button></div>}
    {error && <div className="builder-error" role="alert">{error} <Button variant="plain" onClick={() => setError("")}>Dismiss</Button></div>}
    {unionReady && draftHasWork && askedBases.length>0 && <div className="builder-union" role="status">
      You have an unsaved draft here. Add {askedBases.map(kb=>kb.name).join(" and ")} to it?{" "}
      <Button size="small" variant="primary" onClick={()=>void addUnion(askedBases)}>Add to this draft</Button>{" "}
      <Button size="small" onClick={settleUnion}>Leave the draft as it is</Button>
    </div>}
    {!persistence.ready && !persistence.failure && <p role="status">Opening canvas…</p>}
    <div className="builder-body">
    <BuilderRail items={[
      {label:"Folders",icon:"folders",pressed:mode==="Folders",onClick:()=>setMode("Folders")},
      {label:"Taxonomy",icon:"topics",pressed:mode==="Taxonomy",onClick:()=>setMode("Taxonomy")},
      {label:"Group by concept",icon:"concept",pressed:ask,disabled:!mutable,onClick:()=>{setAskInitialScope("all");setAsk(!ask);}},
      {label:drawing?"Cancel drawing":"Draw group",icon:"draw",pressed:drawing,disabled:!mutable,onClick:()=>setDrawing(!drawing)},
      {label:"Arrange canvas",icon:"arrange",onClick:()=>{setPositions({});setTargetPosition(null);setDepthLimit(null);requestFit();}},
      {label:"Collapse all",icon:"collapse",onClick:()=>{setOpen(new Set());setDepthLimit(null);}},
      {label:"Add all results",icon:"add",disabled:!mutable || !visible.length,onClick:()=>void addAllResults()},
      ...(removal.hiddenIds.size>0 ? [{label:`Restore hidden (${removal.hiddenIds.size})`,icon:"restore",onClick:removal.restoreAll}] : []),
      ...(canvas ? [{label:"Catalog",icon:"catalog",disabled:!!busy,onClick:()=>void switchCanvas(null)}] : []),
      {label:"Back to knowledge base",icon:"back",to:"/"},
    ]} />
    <div className="builder-surface" ref={board} style={{visibility:persistence.ready?"visible":"hidden"}}>
      {dockLinks.length>0 && <BuilderLinks scale={1} width="100%" height="100%" links={dockLinks} />}
      {drag && <BuilderLinks scale={1} width="100%" height="100%" links={[{key:"dragging",kind:"dragging",excluded:true,d:orthogonalPath([{x:drag.x,y:drag.y},{x:(drag.x+drag.toX)/2,y:drag.y},{x:(drag.x+drag.toX)/2,y:drag.toY},{x:drag.toX,y:drag.toY}])}]} />}
      <section className="builder-browser" aria-label="Knowledge catalog">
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
          <div className="builder-viewport-world" ref={view.worldRef} style={{...view.worldStyle, width:geometry.width, height:geometry.height, minWidth:geometry.width, minHeight:geometry.height}}>
          <BuilderLinks links={links} scale={view.scale} width={geometry.width} height={geometry.height} offset={{x:geometry.originX,y:geometry.originY}} />
          {!pinned && <div style={{position:"absolute",left:geometry.originX,top:geometry.originY,zIndex:3}}>{target}</div>}
          {shown.map(({card:c,at})=>{
            const entry=entries.get(c.id)!;
            if(entry.more) return <Button key={c.id} className="builder-card builder-more" data-kind="more" style={{left:geometry.originX+at.x,top:geometry.originY+at.y,width:CARD_WIDTH,height:CARD_HEIGHT}} onClick={()=>activate(entry)}>{entry.node.name}</Button>;
            return <BuilderCard key={c.id} api={cardApi} node={entry.node} left={geometry.originX+at.x} top={geometry.originY+at.y} expanded={entry.expanded}
              count={entry.count} hidden={c.hidden} focused={focus?.id===c.id} selected={selectedOf(entry.node)} ready={entry.node.kind!=="kb" || !!catalogs[entry.node.kb]}
              loading={loading.has(entry.node.kb)} mutable={mutable} />;
          })}
          </div>
        </div>
        <div className="builder-canvas-status" aria-live="polite">
          {mode === "Taxonomy" && <p className="builder-note">Topics use indexed headings. Files without headings appear under their source folders.</p>}
          {initial ? <p role="status">Loading catalog…</p> : !visible.length ? <p>No matching knowledge bases.</p> : null}
        </div>
        <div className="builder-viewport-toolbar builder-zoom-pill" role="group" aria-label="Catalog view controls">
          <Button variant="plain" onClick={requestFit} title="Fit the catalog to this view (F)">Fit</Button>
          <Button variant="plain" onClick={() => view.zoom(-0.1)} aria-label="Zoom out" title="Zoom out">−</Button>
          <output aria-label={`Zoom ${Math.round(view.scale * 100)} percent`}>{Math.round(view.scale * 100)}%</output>
          <Button variant="plain" onClick={() => view.zoom(0.1)} aria-label="Zoom in" title="Zoom in">+</Button>
          <Button variant="plain" onClick={view.reset} title="Return to 100% and the top left">Reset</Button>
        </div>
        <BuilderOverview viewport={catalog} scale={view.scale} world={{width:geometry.width,height:geometry.height}}
          content={{x:geometry.originX+treeBounds.x,y:geometry.originY+treeBounds.y,width:treeBounds.width,height:treeBounds.height}}
          cards={placed.map(p=>({x:geometry.originX+p.at.x,y:geometry.originY+p.at.y}))} cardSize={{width:CARD_WIDTH,height:CARD_HEIGHT}} />
        {rect && <div className="builder-marquee" style={{left:Math.min(rect.x,rect.x2),top:Math.min(rect.y,rect.y2),width:Math.abs(rect.x2-rect.x),height:Math.abs(rect.y2-rect.y)}}/>}
        {menu && <div className="builder-menu" style={{left:menu.x,top:menu.y}}>
          {menu.node?.kind==="kb" && menu.node.kb!==canvas?.kb && <Button variant="plain" onClick={()=>void switchCanvas({kind:"kb",kb:menu.node!.kb})}>Open KB canvas</Button>}
          {menu.node && <Button variant="plain" onClick={()=>hideNode(menu.node!)} title="Hide this item and keep its draft links">Remove from canvas</Button>}
          {menu.node?.files.some(f=>chosen.has(identity(f))) && mutable && <Button variant="plain" onClick={()=>change(menu.node!.files,true,menu.node!.selector)}>Unlink from draft</Button>}
          {menu.node?.files.length ? <Button variant="plain" disabled={!mutable} onClick={()=>collect(menu.node!.files,"manual",menu.node!.name)}>Add selection as group</Button>:null}
          <Button variant="plain" disabled={!mutable} onClick={()=>{setAskInitialScope("all");setAsk(true);}}>Add from Ask</Button>
          <Button variant="plain" disabled={!mutable} onClick={()=>setDrawing(true)}>Draw a group</Button>
          {!!files.length && <Button variant="plain" disabled={!mutable} onClick={()=>collect(files,"manual","Linked files")}>Group linked files</Button>}
          {!!menu.node?.files.length && <Button variant="plain" onClick={()=>{setQuestionsOpen(true);setMenu(null);}}>What can this answer?</Button>}
          <Button variant="plain" onClick={()=>setOpen(new Set())}>Collapse all</Button>
          <Button variant="plain" onClick={requestFit}>Fit to frame</Button>
        </div>}
      </section>
      <div className="builder-dock">
        {pinned && target}
        {(focus || hits || questionsOpen) && <aside className="builder-inspector" aria-label="Selection details">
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
          {hits && <div><Button onClick={() => setHits(null)}>Close results</Button>
            <h2>{hits.length} results</h2>{hits.map((hit,i) => <article key={i}><strong>{hit.path}</strong><p>{hit.snippet || hit.text}</p></article>)}</div>}
          {hits && <details className="builder-package-matches"><summary>Optional package matches ({packageHits.length+questionPackageHits.length})</summary>
            {packageHits.map((item,i)=><article key={item.package_id+":"+i}><strong>{item.package_id}</strong><small>{item.origin} · {item.source} / {item.path} · revision {item.revision}</small>
              <details><summary>Matching trace</summary><p>{Array.isArray(item.discovery_path)?item.discovery_path.join(" → "):item.discovery_path || "Package match"}</p></details>
              {[...item.passages,...(item.question_passages??[])].map((passage,j)=><details key={passage.chunk_id+":"+j}><summary>{passage.question_id?"Question evidence":"Evidence passage"}</summary><blockquote>{passage.text}</blockquote>
                <small>{passage.chunk_id}{passage.locator?.kind==="text_span"?" · bytes "+passage.locator.start+"–"+passage.locator.end:""}{passage.evidence_revision!=null ? " · revision "+passage.evidence_revision : ""}</small>
                <Button onClick={()=>inspect(fileFocus({origin:item.origin,id:item.artifact_id,source:item.source,path:item.path}))}>Open evidence file</Button></details>)}
            </article>)}
            {questionPackageHits.map((item,i)=><article key={"question:"+item.package_id+":"+i}><strong>{item.package_id}</strong><small>Found via question · {item.origin} · {item.source} / {item.path} · revision {item.revision}</small>
              <details><summary>Matching trace</summary><p>{Array.isArray(item.discovery_path)?item.discovery_path.join(" → "):item.discovery_path || "Question companion match"}</p></details>
              {item.passages.map((passage,j)=><details key={passage.chunk_id+":"+j}><summary>Evidence passage</summary><blockquote>{passage.text}</blockquote>
                <small>{passage.chunk_id}{passage.evidence_revision!=null ? " · revision "+passage.evidence_revision : ""}</small>
                <Button onClick={()=>inspect(fileFocus({origin:item.origin,id:item.artifact_id,source:item.source,path:item.path}))}>Open evidence file</Button></details>)}
            </article>)}
          </details>}
          {!hits && (focus ? <>
            <small>{focus.kind === "kb" ? "Knowledge base" : focus.kind === "topic" ? "Taxonomy" : focus.kind} · {focus.kb}</small>
            <h2>{focus.name}</h2>
            {focus.kind==="group" && mutable && <Button onClick={()=>{setGroups(prev=>prev.filter(g=>g.uid!==focus.id));setFocus(null);}}>Ungroup and keep links</Button>}
            {focus.description && <p>{focus.description}</p>}
            {focus.kind==="kb" && <Button disabled={!mutable} onClick={()=>{const found=bases.find(b=>b.id===focus.kb);if(found)void addBase(found);}}>Add all files</Button>}
            <p>{plural(focus.files.length)} selected · {focus.files.filter(f=>chosen.has(identity(f))).length} linked to the draft</p>
            <details><summary>Provenance</summary><p>Each file retains its original knowledge base, source and path when the new KB is built.</p>{focus.files.map(f=><details key={identity(f)}><summary>{f.path}</summary><p>Knowledge base: {f.origin} · Source: {f.source}</p><p>Groups: {groups.filter(g=>g.members.some(member=>identity(member)===identity(f))).map(g=>g.name).join(", ") || "None"}</p><Button onClick={()=>inspect(fileFocus(f))}>Inspect file</Button></details>)}</details>
            {!focus.file && <div><Button onClick={()=>{
              const counts = new Map<string,number>();
              for(const file of focus.files) counts.set(file.source,(counts.get(file.source) ?? 0)+1);
              const top = [...counts].sort((a,b)=>b[1]-a[1]).slice(0,3).map(([source,count])=>`${source} (${count})`).join(", ");
              const examples = focus.files.slice(0,3).map(f=>f.path).join(", ");
              const baseCount = new Set(focus.files.map(f=>f.origin)).size;
              setSelectionSummary(`${plural(focus.files.length)} from ${counts.size} ${counts.size === 1 ? "source" : "sources"} across ${baseCount} ${baseCount === 1 ? "knowledge base" : "knowledge bases"}; ${focus.files.filter(f=>chosen.has(identity(f))).length} linked. ${top ? `Top sources: ${top}. ` : ""}${examples ? `Example files: ${examples}.` : "Expand this item to load its files."}`);
            }}>Summarize selection</Button>{selectionSummary && <p>{selectionSummary}</p>}</div>}
            {focus.file && previewKey && <div className="builder-summary">
              {summary?.text ? <p>{summary.text}</p> : <>
                <Button disabled={!!summary && !summary.error} onClick={()=>void summarize(focus.file!,previewKey)}>
                  {summary && !summary.error ? "Summarizing…" : "Generate summary"}</Button>
                {summary?.error && <p role="alert">{summary.error}</p>}</>}
            </div>}
            {focus.file && groups.filter(g=>g.members.some(f=>identity(f)===identity(focus.file!))).map(g=>
              <small key={g.uid}>{g.name} · {g.kind} · {g.query} · {g.scope}</small>)}
            {focus.file && <p className="builder-path">{focus.file.source} / {focus.file.path}</p>}
            {focus.file && <BuilderCompanionHistory artifactId={focus.file.id} origin={focus.file.origin} scope={saved ? {composition_id:saved} : {expression:selectionExpression([focus.file])}} />}
            {mutable && focus.files.length > 0 && <Button onClick={() => change(focus.files, !!included,focus.selector)}>
              {included ? "Remove " : "Connect "}{plural(focus.files.length)}</Button>}
            {focus.file ? <pre aria-label="File preview">{preview}</pre> :
              <p>{plural(focus.files.length)} in this selection. Each file is included once, even when it appears under several topics.</p>}
          </> : <><small>Inspector</small><h2>Explore the catalog</h2>
            <p>Open a KB, then expand a source, folder or topic. Select a file to read it before connecting it.</p></>)}
          </>}
        </aside>}
      </div>
    </div>
    </div>
  </div>;
}
