import type { Member } from "./builderTree";

/** Build an exact-file Find request. An empty scope cannot turn into all KBs. */
export function conceptSearchForScope(query:string,files:Member[]) {
  const unique=[...new Map(files.map(file=>[`${file.origin}\0${file.id}\0${file.source}\0${file.path}`,file])).values()];
  if(!query.trim()||!unique.length)return null;
  return {
    query:query.trim(),
    depth:"deep" as const,
    knowledge_bases:[...new Set(unique.map(file=>file.origin))],
    files:unique.map(({origin,id,source,path})=>({origin,id,source,path})),
    limit:10,
  };
}

/** Group only returned file hits; a content match may not mention the query in its path. */
export function groupSources(files:Member[]) {
  const groups=new Map<string,Member[]>();
  const seen=new Set<string>();
  for(const file of files) {
    const identity=`${file.origin}\0${file.id}\0${file.source}\0${file.path}`;
    if(seen.has(identity))continue;
    seen.add(identity);
    const key=file.origin+"\0"+file.source;
    groups.set(key,[...(groups.get(key)??[]),file]);
  }
  return [...groups.entries()].flatMap(([key,members])=>{
    const first=members[0];
    return first?[{origin:key.split("\0")[0],source:first.source,count:members.length,files:members}]:[];
  });
}

export type TopBarAskScope = {
  composition_id?: string;
  expression?: Record<string, unknown>;
  target?: Record<string, unknown>;
};

/** Build a scoped /compositions/ask body; refuse blank queries or empty drafts. */
export function compositionAskPayload(
  question: string,
  scope: TopBarAskScope,
  fileCount: number,
  limit = 4,
) {
  const trimmed = question.trim();
  if (!trimmed) return null;
  if (scope.composition_id) {
    return {
      composition_v1: true as const,
      composition_id: scope.composition_id,
      ...(scope.target ? { target: scope.target } : {}),
      question: trimmed,
      limit,
    };
  }
  if (!scope.expression || fileCount < 1) return null;
  return {
    composition_v1: true as const,
    expression: scope.expression,
    ...(scope.target ? { target: scope.target } : {}),
    question: trimmed,
    limit,
  };
}
