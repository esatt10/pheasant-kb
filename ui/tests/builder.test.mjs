import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { catalogTree, selectionExpression, identity, reviewDrift } = await load("pages/builderTree.ts");
const { canvasGeometry, routeCanvasLink } = await load("pages/builderCanvasGeometry.ts");
const file = { id: "a", source: "guides", path: "handbook/ops/plan.md", taxonomy: [["Team", "Delivery"], ["Team", "Engineering"]] };
const values = map => Array.from(map.values());

test("folder selectors contain descendants but never a similarly named sibling", () => {
  const root = values(catalogTree("region", [file, { ...file, id: "b", path: "handbook/ops-old/b.md" }], false))[0];
  const handbook = values(root.children)[0];
  assert.equal(handbook.files.size, 2);
  const ops = values(handbook.children).find(n => n.label === "ops");
  assert.deepEqual(root.selector, {type:"source",kb:"region",source:"guides"});
  assert.deepEqual(ops.selector, {type:"folder",kb:"region",source:"guides",folder:"handbook/ops"});
  assert.deepEqual(values(ops.files).map(d => d.id), ["a"]);
  assert.equal(values(ops.children)[0].label, "plan.md");
});

test("topic memberships resolve to one whole file across headings", () => {
  const team = values(catalogTree("region", [file], true))[0];
  assert.equal(team.children.size, 2);
  assert.equal(team.files.size, 1);
  assert.deepEqual(values(team.children)[0].selector, {type:"taxonomy",kb:"region",path:["Team","Delivery"]});
  const selected = values(team.files);
  const expression = selectionExpression(selected);
  assert.deepEqual(expression.items[0], { type: "files", input: { type: "leaf", kb: "region" },
    files: [{ id: "a", source: "guides", path: "handbook/ops/plan.md" }] });
  assert.notEqual(identity(selected[0]), identity({ ...selected[0], origin: "another" }));
});

test("live rules preserve nested remove and reconnect order beside exact files", () => {
  const rules = [
    {include:true,selector:{type:"source",kb:"region",source:"guides"}},
    {include:false,selector:{type:"folder",kb:"region",source:"guides",folder:"handbook"}},
    {include:true,selector:{type:"folder",kb:"region",source:"guides",folder:"handbook/ops"}},
  ];
  const expression = selectionExpression([{...file,origin:"region"}], rules);
  assert.deepEqual(expression.items[0].rules.map(r=>[r.include,r.selector.type]), [[true,"source"],[false,"folder"],[true,"folder"]]);
  assert.equal(expression.items[0].rules[1].selector.folder,"handbook");
  assert.equal(expression.items[1].items[0].files[0].id,"a");
  const removal = selectionExpression([], [{include:false,selector:{type:"files",files:[{...file,origin:"region"},{...file,origin:"second"}]}}]);
  assert.deepEqual(removal.items[0].rules.map(r=>[r.include,r.selector.type,r.selector.input.kb]), [[false,"files","region"],[false,"files","second"]]);
});

test("large selections stay exact and grouped by origin", () => {
  const docs = Array.from({length: 1001}, (_, i) => ({ ...file, origin: "region", id: String(i) }));
  const expression = selectionExpression([...docs, { ...file, origin: "second" }]);
  assert.deepEqual(expression.items.map(i => [i.input.kb, i.files.length]), [["region",1000],["region",1],["second",1]]);
});

test("review detects missing, moved and duplicate files without dropping valid selections", () => {
  const selected = Array.from({length: 1602}, (_, i) => ({ ...file, origin: "first", id: String(i) }));
  selected.push(...Array.from({length: 5}, (_, i) => ({ ...file, origin: "second", id: String(i) })));
  assert.deepEqual(reviewDrift(selected, [...selected].reverse()), {missing: [], changed: false});
  const current = selected.slice(1).map((entry, i) => i === 0 ? {...entry, path: "moved.md"} : entry);
  assert.deepEqual(reviewDrift(selected, current).missing, selected.slice(0, 2));
  assert.equal(reviewDrift(selected, current).changed, true);
  assert.equal(reviewDrift(selected, [...selected.slice(0, -1), selected[0]]).changed, true);
});

test("canvas geometry accommodates negative coordinates without moving its origin during ordinary drags", () => {
  const baseline = canvasGeometry({}, {x: 500, y: 20}, {width: 400, height: 500});
  const moved = canvasGeometry({node: {x: -250, y: -180}}, {x: 500, y: 20}, {width: 400, height: 500});
  assert.equal(moved.originX, baseline.originX);
  assert.equal(moved.originY, baseline.originY);
  assert.ok(moved.width >= baseline.width);
  assert.ok(moved.height >= baseline.height);
  const far = canvasGeometry({node: {x: -5000, y: 20}}, {x: 500, y: 20}, {width: 400, height: 500});
  assert.ok(far.originX > moved.originX);
});

test("canvas links route around intervening cards", () => {
  const path = routeCanvasLink({x: 20, y: 50}, {x: 300, y: 50}, [
    {left: 125, right: 200, top: 20, bottom: 80},
  ]);
  assert.match(path, /V\d+ H/);
  assert.notEqual(path, "M20,50 H38 V50 H282 V50 H300");
});
