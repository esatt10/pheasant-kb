import type { CatalogFile } from "../api/builderCatalog";

export type Member = CatalogFile & { origin: string };
export type LiveSelector = {type:"kb";kb:string} | {type:"source";kb:string;source:string} |
  {type:"folder";kb:string;source:string;folder:string} | {type:"taxonomy";kb:string;path:string[]};
export type SelectionRule = {include:boolean; selector:LiveSelector | {type:"files";files:Member[]}};
export type Branch = {
  key: string;
  label: string;
  kind: "source" | "folder" | "topic" | "file";
  children: Map<string, Branch>;
  files: Map<string, Member>;
  file?: Member;
  selector?: LiveSelector;
};
export const identity = (doc: Member) => JSON.stringify([doc.origin, doc.id]);
export const keyFor = (kb: string, path: string[]) => JSON.stringify([kb, ...path]);

/** Compare the exact selections to the authorized preview without broadening them. */
export function reviewDrift(selected: Member[], current: Member[]) {
  const byId = new Map(current.map(file => [identity(file), file]));
  const chosen = new Map(selected.map(file => [identity(file), file]));
  const same = (a: Member, b: Member) => identity(a) === identity(b) && a.source === b.source && a.path === b.path;
  const missing = selected.filter(file => {
    const found = byId.get(identity(file));
    return !found || !same(file, found);
  });
  const changed = missing.length > 0 || current.length !== selected.length || byId.size !== current.length ||
    current.some(file => { const found = chosen.get(identity(file)); return !found || !same(file, found); });
  return { missing, changed };
}

/** Each taxonomy appearance points back to the same whole, authorized document. */
export function catalogTree(kb: string, docs: CatalogFile[], taxonomy: boolean) {
  const roots = new Map<string, Branch>();
  for (const doc of docs) {
    const file = { ...doc, origin: kb };
    const parts = doc.path.split("/");
    const name = parts.pop() || doc.path;
    const paths = taxonomy
      ? (doc.taxonomy?.filter(path => path.length) ?? [])
      : [[doc.source, ...parts]];
    if (!paths.length) paths.push(["Unclassified", doc.source, ...parts]);
    for (const path of paths) {
      let siblings = roots;
      const trail: string[] = [taxonomy ? "topic" : "path"];
      for (const [index, label] of [...path, name].entries()) {
        const leaf = index === path.length;
        trail.push(leaf ? "file:" + doc.id : "group:" + label);
        const key = keyFor(kb, trail);
        let node = siblings.get(key);
        if (!node) {
          const selector:LiveSelector|undefined = leaf ? undefined : taxonomy
            ? {type:"taxonomy",kb,path:path.slice(0,index+1)}
            : index ? {type:"folder",kb,source:path[0],folder:path.slice(1,index+1).join("/")}
              : {type:"source",kb,source:path[0]};
          node = { key, label, selector, kind: leaf ? "file" : taxonomy ? "topic" : index ? "folder" : "source",
            children: new Map(), files: new Map(), file: leaf ? file : undefined };
          siblings.set(key, node);
        }
        node.files.set(identity(file), file);
        siblings = node.children;
      }
    }
  }
  return roots;
}

export function selectionExpression(files: Member[], rules: SelectionRule[] = []): Record<string,unknown> {
  const groups = new Map<string, Pick<Member, "source" | "path" | "id">[]>();
  for (const { origin, id, source, path } of files) {
    if (!groups.has(origin)) groups.set(origin, []);
    groups.get(origin)!.push({ id, source, path });
  }
  const items = [];
  for (const [kb, group] of groups) {
    // Each exact selector is bounded by the server. Never broaden an
    // oversize folder to a source or KB just to fit the request.
    for (let i = 0; i < group.length; i += 1000) {
      items.push({ type: "files", input: { type: "leaf", kb }, files: group.slice(i, i + 1000) });
    }
  }
  const exact = items.length ? { type: "union", items } : {type:"empty"};
  const operations: {include:boolean;selector:Record<string,unknown>}[] = [];
  for (const {include,selector} of rules) {
    let item:Record<string,unknown>;
    if(selector.type === "files") {
      const grouped = selectionExpression(selector.files) as {items?:Record<string,unknown>[]};
      for(const selected of grouped.items ?? []) operations.push({include,selector:selected});
      continue;
    }
    else if(selector.type === "kb") item={type:"leaf",kb:selector.kb};
    else if(selector.type === "taxonomy") item={type:"taxonomy",input:{type:"leaf",kb:selector.kb},path:selector.path};
    else if(selector.type === "source") item={type:"source",input:{type:"leaf",kb:selector.kb},source:selector.source};
    else item={type:"folder",input:{type:"leaf",kb:selector.kb},source:selector.source,folder:selector.folder};
    operations.push({include,selector:item});
  }
  return rules.length ? {type:"union",items:[{type:"rules",rules:operations},exact]} : exact;
}
