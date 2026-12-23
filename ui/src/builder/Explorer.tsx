import { useMemo, useState } from "react";
import { Button, Checkbox, SegmentedControl, TextInput } from "../components/form";
import { searchMeaning, type MeaningHit } from "./data";
import { buildTree, included, nameMatcher, setFiles, setPick, sourceName, targetKey, type Doc, type Picks, type TreeNode } from "./model";

const SHOWN = 200;
type How = "name" | "meaning";

const HOW: { value: How; label: string; title: string }[] = [
  { value: "name", label: "Name", title: "Match names and folders. * and ? are wildcards: *.md, guides/**" },
  { value: "meaning", label: "Meaning", title: "Find files about something, whatever words they use" },
];

export function Tick({ checked, mixed, label, disabled, onChange }: { checked: boolean; mixed: boolean; label: string; disabled: boolean; onChange: (next: boolean) => void }) {
  return (
    <Checkbox
      aria-label={label}
      checked={checked}
      disabled={disabled}
      ref={(el) => { if (el) el.indeterminate = mixed; }}
      onChange={() => onChange(!checked)}
    />
  );
}

export function Explorer({
  kb,
  name,
  docs,
  error,
  picks,
  editable,
  drill,
  openPath,
  onPicks,
  onOpenFile,
}: {
  kb: string;
  name: string;
  docs: Doc[] | null;
  error: string | null;
  picks: Picks;
  editable: boolean;
  drill: boolean;
  openPath: Doc | null;
  onPicks: (next: Picks) => void;
  onOpenFile: (doc: Doc) => void;
}) {
  const [how, setHow] = useState<How>("name");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const [more, setMore] = useState<Record<string, number>>({});
  const [at, setAt] = useState<string[]>([]);
  const [hits, setHits] = useState<{ query: string; found: (MeaningHit & { doc: Doc })[] } | null>(null);
  const [searching, setSearching] = useState(false);
  const [problem, setProblem] = useState("");

  const match = how === "name" ? nameMatcher(kb, query) : null;
  const matched = useMemo(() => (docs && match ? docs.filter(match) : null), [docs, how, query, kb]);
  const shown = matched ?? docs;
  const tree = useMemo(() => (shown ? buildTree(kb, shown) : []), [shown, kb]);
  const kept = useMemo(() => new Set((docs ?? []).filter((doc) => included(picks, doc))), [docs, picks]);
  const filtering = matched !== null;

  const tickNode = (node: TreeNode, on: boolean) => onPicks(filtering ? setFiles(picks, node.docs, on) : setPick(picks, node.target, on));
  const tickAll = (list: readonly Doc[], on: boolean) => onPicks(list === docs ? setPick(picks, { level: "kb" }, on) : setFiles(picks, list, on));
  const stateOf = (list: readonly Doc[]) => {
    let n = 0;
    for (const doc of list) if (kept.has(doc)) n++;
    return { n, all: list.length > 0 && n === list.length, some: n > 0 && n < list.length };
  };

  async function search() {
    const wanted = query.trim();
    if (!wanted || !docs || searching) return;
    setSearching(true);
    setProblem("");
    setHits(null);
    try {
      const byPath = new Map(docs.map((doc) => [`${doc.source}\n${doc.path}`, doc]));
      const found = (await searchMeaning(kb, wanted)).flatMap((hit) => {
        const doc = byPath.get(`${hit.source}\n${hit.path}`);
        return doc ? [{ ...hit, doc }] : [];
      });
      setHits({ query: wanted, found });
    } catch (reason) {
      setProblem(reason instanceof Error ? reason.message : "The search failed.");
    } finally {
      setSearching(false);
    }
  }

  const row = (node: TreeNode, level: number) => {
    const state = stateOf(node.docs);
    const openByDefault = filtering ? (matched?.length ?? 0) <= 300 : level === 0 && tree.length === 1;
    const expanded = open.has(node.key) !== openByDefault;
    const current = node.doc && openPath && node.doc.source === openPath.source && node.doc.path === openPath.path;
    return (
      <div key={node.key} role={drill ? undefined : "treeitem"} aria-expanded={drill || node.doc ? undefined : expanded} aria-selected={drill ? undefined : !!current}>
        <div className={`kb-row${current ? " is-current" : ""}`} style={drill ? undefined : { paddingLeft: 6 + level * 16 }}>
          <Tick checked={state.all} mixed={state.some} disabled={!editable} label={`Include ${node.name}`} onChange={(on) => tickNode(node, on)} />
          <Button
            variant="plain"
            className="kb-row__name"
            title={node.doc ? `${node.doc.source}/${node.doc.path}` : node.name}
            onClick={() => {
              if (node.doc) onOpenFile(node.doc);
              else if (drill) setAt([...at, node.key]);
              else setOpen((held) => { const next = new Set(held); if (!next.delete(node.key)) next.add(node.key); return next; });
            }}
          >
            {node.doc ? <span className="kb-row__twist" aria-hidden="true" /> : <span className="kb-row__twist" aria-hidden="true">{drill ? "" : expanded ? "▾" : "▸"}</span>}
            <span className="kb-row__label">{node.name}</span>
            {node.doc ? null : <small>{state.n && !state.all ? `${state.n.toLocaleString()} of ` : ""}{node.docs.length.toLocaleString()}{drill ? "  ›" : ""}</small>}
          </Button>
        </div>
        {!drill && !node.doc && expanded ? <div role="group">{rows(node.children, node.key, level + 1)}</div> : null}
      </div>
    );
  };
  const rows = (nodes: TreeNode[], parent: string, level: number) => {
    const limit = more[parent] ?? SHOWN;
    return (
      <>
        {nodes.slice(0, limit).map((node) => row(node, level))}
        {nodes.length > limit ? (
          <Button size="small" className="kb-row__more" onClick={() => setMore((held) => ({ ...held, [parent]: limit + SHOWN * 5 }))}>
            Show more ({(nodes.length - limit).toLocaleString()})
          </Button>
        ) : null}
      </>
    );
  };

  if (error) return <p className="error kb-explorer__note" role="alert">{error}</p>;
  if (!docs) return <p className="muted kb-explorer__note" role="status"><span className="spinner" /> Loading the files in {name}…</p>;

  const trail: TreeNode[] = [];
  let level = tree;
  for (const key of at) {
    const node = level.find((entry) => entry.key === key);
    if (!node) break;
    trail.push(node);
    level = node.children;
  }
  const whole = stateOf(shown ?? []);
  const meaning = how === "meaning";
  const found = hits?.found.map((hit) => hit.doc) ?? [];
  const foundState = stateOf(found);

  return (
    <div className="kb-explorer">
      <form
        className="kb-explorer__search"
        role="search"
        onSubmit={(event) => { event.preventDefault(); if (meaning) void search(); }}
      >
        <TextInput
          type="search"
          value={query}
          aria-label={meaning ? "Find files by meaning" : "Find files by name"}
          placeholder={meaning ? "What the files are about" : "Name or wildcard: *.md, guides/**"}
          onChange={(event) => { setQuery(event.target.value); setAt([]); if (!event.target.value) setHits(null); }}
        />
        <SegmentedControl value={how} aria-label="Search by" options={HOW} onChange={(next) => { setHow(next); setAt([]); setProblem(""); }} />
        {meaning ? <Button type="submit" size="small" pending={searching} disabled={!query.trim()}>Search</Button> : null}
      </form>
      {problem ? <p className="error kb-explorer__note" role="alert">{problem}</p> : null}
      {meaning && hits ? (
        <>
          <div className="kb-row kb-row--all">
            <Tick checked={foundState.all} mixed={foundState.some} disabled={!editable || !found.length} label="Include every match" onChange={(on) => tickAll(found, on)} />
            <span className="kb-row__label">{found.length ? `${found.length} closest ${found.length === 1 ? "file" : "files"}` : "No matches"}</span>
          </div>
          {found.length ? null : <p className="muted kb-explorer__note">Meaning search needs a region with an embedding model. Searching by name always works.</p>}
          <div className="kb-explorer__list">
            {hits.found.map((hit) => (
              <div className="kb-row kb-row--hit" key={`${hit.source}/${hit.path}`}>
                <Tick checked={kept.has(hit.doc)} mixed={false} disabled={!editable} label={`Include ${hit.path}`} onChange={(on) => tickAll([hit.doc], on)} />
                <Button variant="plain" className="kb-row__name" onClick={() => onOpenFile(hit.doc)}>
                  <span className="kb-row__label">{sourceName(kb, hit.source)}/{hit.path}</span>
                  <small>{hit.snippet}</small>
                </Button>
              </div>
            ))}
          </div>
        </>
      ) : (
        <>
          {drill && trail.length ? (
            <nav className="kb-explorer__crumbs" aria-label="Folder">
              <Button variant="plain" onClick={() => setAt([])}>{name}</Button>
              {trail.map((node, index) => (
                <span key={node.key}> / <Button variant="plain" aria-current={index === trail.length - 1 ? "page" : undefined} onClick={() => setAt(at.slice(0, index + 1))}>{node.name}</Button></span>
              ))}
            </nav>
          ) : (
            <div className="kb-row kb-row--all">
              <Tick checked={whole.all} mixed={whole.some} disabled={!editable || !shown?.length} label={filtering ? "Include every match" : `Include everything in ${name}`} onChange={(on) => tickAll(shown ?? [], on)} />
              <span className="kb-row__label">{filtering ? `${(shown ?? []).length.toLocaleString()} matching` : "Everything"}</span>
              <small>{whole.n.toLocaleString()} of {(shown ?? []).length.toLocaleString()} included</small>
            </div>
          )}
          <div className="kb-explorer__list" role={drill ? undefined : "tree"} aria-label={`Files in ${name}`}>
            {drill ? rows(level, targetKey(trail[trail.length - 1]?.target ?? { level: "kb" }), 0) : rows(tree, "", 0)}
            {shown?.length ? null : <p className="muted kb-explorer__note">{filtering ? "Nothing matches that." : "This knowledge base has no files yet."}</p>}
          </div>
        </>
      )}
    </div>
  );
}
