import { test } from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const { conceptSearchForScope, groupSources } = await load("pages/builderTopBarModel.ts");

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
