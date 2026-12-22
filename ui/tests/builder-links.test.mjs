import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const P = await load("pages/builderLinkPaths.ts");
const box = (x, y) => ({ x, y, width: 330, height: 56 });
const commands = d => d.match(/[A-Za-z]/g) ?? [];

test("tree links are right angles with 8 px corners and no curves", () => {
  const segments = P.treeLinks(box(0, 100), [
    { key: "a", box: box(450, 0), excluded: false },
    { key: "b", box: box(450, 100), excluded: false },
    { key: "c", box: box(450, 200), excluded: true },
  ], 120);
  for (const segment of segments) {
    assert.ok(commands(segment.d).every(c => "MHVA".includes(c)), segment.d);
    for (const [, rx, ry] of segment.d.matchAll(/A([\d.]+),([\d.]+)/g)) { assert.equal(Number(rx), 8); assert.equal(Number(ry), 8); }
  }
  assert.equal(P.LINK_RADIUS, 8);
  assert.equal(P.LINK_WIDTH, 1.5);
});

test("one trunk is shared by every child of a parent", () => {
  const segments = P.treeLinks(box(0, 100), [0, 1, 2, 3].map(i => ({ key: "k" + i, box: box(450, i * 80), excluded: false })), 120);
  const trunkX = 330 + 60;
  assert.equal(segments.filter(s => s.key === "trunk").length, 1);
  assert.equal(segments.filter(s => s.key === "stem").length, 1);
  for (const child of segments.filter(s => s.key.startsWith("k"))) assert.ok(child.d.startsWith(`M${trunkX},`), child.d);
});

test("excluded children are marked for a dashed stroke and included ones solid", () => {
  const segments = P.treeLinks(box(0, 0), [
    { key: "in", box: box(450, 0), excluded: false },
    { key: "out", box: box(450, 80), excluded: true },
  ], 120);
  assert.equal(segments.find(s => s.key === "in").excluded, false);
  assert.equal(segments.find(s => s.key === "out").excluded, true);
  const view = readFileSync(new URL("../src/pages/builderLinks.tsx", import.meta.url), "utf8");
  assert.match(view, /strokeDasharray=\{link\.excluded/);
  assert.match(view, /LINK_WIDTH \/ \(scale/);
});

test("draft links reuse the same orthogonal renderer", () => {
  const routed = P.draftLink({ x: 0, y: 0 }, { x: 300, y: 120 }, "M0,0 H18 V60 H282 V120 H300");
  assert.ok(commands(routed).every(c => "MHVA".includes(c)), routed);
  assert.ok(commands(P.draftLink({ x: 0, y: 0 }, { x: 300, y: 120 })).every(c => "MHVA".includes(c)));
});

test("the old branch curves and CSS branch borders are gone", () => {
  const css = readFileSync(new URL("../src/pages/knowledgeBuilder.css", import.meta.url), "utf8");
  const page = readFileSync(new URL("../src/pages/KnowledgeBuilder.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(css, /builder-branches/);
  assert.doesNotMatch(page, /builderBranchPath|builder-branches/);
  assert.match(page, /<BuilderLinks /);
});
