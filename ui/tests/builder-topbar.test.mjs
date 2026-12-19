import { test } from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const { compositionAskPayload, conceptSearchForScope, groupSources } = await load("pages/builderTopBarModel.ts");

const members = [
  {origin:"ops",id:"a",source:"Runbooks",path:"queue.md"},
  {origin:"ops",id:"a",source:"Runbooks",path:"queue.md"},
  {origin:"sales",id:"b",source:"Runbooks",path:"playbook.md"},
];

test("Find sends only unique files and KBs from its explicit scope", () => {
  assert.deepEqual(conceptSearchForScope("  timeout ",members), {
    query:"timeout",depth:"deep",knowledge_bases:["ops","sales"],
    files:[members[0],members[2]],limit:10,
  });
});

test("an empty scope never broadens Find to all accessible knowledge bases", () => {
  assert.equal(conceptSearchForScope("timeout",[]),null);
  assert.equal(conceptSearchForScope("  ",members),null);
});

test("returned file hits group by source and origin without counting duplicates", () => {
  const found=groupSources(members);
  assert.deepEqual(found.map(({origin,source,count})=>({origin,source,count})),[
    {origin:"ops",source:"Runbooks",count:1},
    {origin:"sales",source:"Runbooks",count:1},
  ]);
});

test("Ask payload binds strictly to a saved composition or nonempty draft expression", () => {
  const expr = { type: "union", items: [{ type: "leaf", kb: "ops" }] };
  assert.equal(compositionAskPayload("timeout", { expression: expr }, 0), null);
  assert.equal(compositionAskPayload("  ", { composition_id: "saved" }, 1), null);
  assert.deepEqual(compositionAskPayload(" timeout ", { composition_id: "saved" }, 0, 4), {
    composition_v1: true,
    composition_id: "saved",
    question: "timeout",
    limit: 4,
  });
  assert.deepEqual(compositionAskPayload("timeout", { expression: expr, target: { type: "empty" } }, 2, 4), {
    composition_v1: true,
    expression: expr,
    target: { type: "empty" },
    question: "timeout",
    limit: 4,
  });
});
