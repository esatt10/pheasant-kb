import type { CatalogFile } from "../api/builderCatalog";

export type Member = CatalogFile & { origin: string };
export type Branch = {
  key: string;
  label: string;
  kind: "source" | "folder" | "topic" | "file";
  children: Map<string, Branch>;
  files: Map<string, Member>;
  file?: Member;
};
export const identity = (doc: Member) => JSON.stringify([doc.origin, doc.id]);
export const keyFor = (kb: string, path: string[]) => JSON.stringify([kb, ...path]);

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
          node = { key, label, kind: leaf ? "file" : taxonomy ? "topic" : index ? "folder" : "source",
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

export function selectionExpression(files: Member[]) {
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
  return { type: "union", items };
}
