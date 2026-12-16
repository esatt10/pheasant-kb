import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { catalogTree, selectionExpression, identity } = await load("pages/builderTree.ts");
const file = { id: "a", source: "guides", path: "handbook/ops/plan.md", taxonomy: [["Team", "Delivery"], ["Team", "Engineering"]] };
const values = map => Array.from(map.values());

test("folder selectors contain descendants but never a similarly named sibling", () => {
  const root = values(catalogTree("region", [file, { ...file, id: "b", path: "handbook/ops-old/b.md" }], false))[0];
  const handbook = values(root.children)[0];
  assert.equal(handbook.files.size, 2);
  const ops = values(handbook.children).find(n => n.label === "ops");
  assert.deepEqual(values(ops.files).map(d => d.id), ["a"]);
  assert.equal(values(ops.children)[0].label, "plan.md");
});

test("topic memberships resolve to one whole file across headings", () => {
  const team = values(catalogTree("region", [file], true))[0];
  assert.equal(team.children.size, 2);
  assert.equal(team.files.size, 1);
  const selected = values(team.files);
  const expression = selectionExpression(selected);
  assert.deepEqual(expression.items[0], { type: "files", input: { type: "leaf", kb: "region" },
    files: [{ id: "a", source: "guides", path: "handbook/ops/plan.md" }] });
  assert.notEqual(identity(selected[0]), identity({ ...selected[0], origin: "another" }));
});

test("large selections stay exact and grouped by origin", () => {
  const docs = Array.from({length: 1001}, (_, i) => ({ ...file, origin: "region", id: String(i) }));
  const expression = selectionExpression([...docs, { ...file, origin: "second" }]);
  assert.deepEqual(expression.items.map(i => [i.input.kb, i.files.length]), [["region",1000],["region",1],["second",1]]);
});
