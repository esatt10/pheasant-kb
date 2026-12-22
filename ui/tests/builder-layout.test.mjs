import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const L = await load("pages/builderLayout.ts");

function random(seed) {
  let state = seed >>> 0;
  return () => { state = (state * 1664525 + 1013904223) >>> 0; return state / 2 ** 32; };
}

function tree(count, seed, maxChildren = 6) {
  const next = random(seed);
  const roots = [];
  const all = [];
  for (let i = 0; i < count; i++) {
    const node = { id: "n" + i, children: [] };
    const open = all.filter(candidate => candidate.children.length < maxChildren);
    if (!all.length || next() < 0.05 || !open.length) roots.push(node);
    else open[Math.floor(next() * open.length)].children.push(node);
    all.push(node);
  }
  return roots;
}

const leaf = id => ({ id, children: [] });

test("cards never overlap after Arrange on random trees", () => {
  for (let seed = 1; seed <= 25; seed++) {
    const layout = L.tidyLayout(tree(150 + seed * 7, seed));
    assert.equal(L.overlaps(layout.cards), 0, "seed " + seed);
    assert.equal(new Set(layout.cards.map(card => card.id)).size, layout.cards.length);
  }
});

test("siblings sit 12 px apart, subtrees 28 px, levels 120 px", () => {
  const roots = [{ id: "root", children: [leaf("a"), leaf("b"), { id: "c", children: [leaf("c1"), leaf("c2")] }, leaf("d")] }];
  const { byId } = L.tidyLayout(roots);
  const H = L.CARD_HEIGHT, W = L.CARD_WIDTH;
  assert.equal(byId.get("b").y - (byId.get("a").y + H), L.SIBLING_GAP);
  assert.equal(byId.get("c1").y - (byId.get("b").y + H), L.SUBTREE_GAP);
  assert.equal(byId.get("c2").y - (byId.get("c1").y + H), L.SIBLING_GAP);
  assert.equal(byId.get("d").y - (byId.get("c2").y + H), L.SUBTREE_GAP);
  assert.equal(byId.get("a").x - (byId.get("root").x + W), L.LEVEL_GAP);
  assert.equal(byId.get("c1").x - (byId.get("c").x + W), L.LEVEL_GAP);
  assert.equal(byId.get("c").y + H / 2, (byId.get("c1").y + byId.get("c2").y + H) / 2);
  assert.equal([L.SIBLING_GAP, L.SUBTREE_GAP, L.LEVEL_GAP].join(), "12,28,120");
});

test("separate roots stack one subtree gap apart", () => {
  const { byId } = L.tidyLayout([leaf("x"), leaf("y")]);
  assert.equal(byId.get("y").y - byId.get("x").y - L.CARD_HEIGHT, L.SUBTREE_GAP);
});

test("a depth limit collapses the deepest level into a count", () => {
  const roots = [{ id: "r", children: [{ id: "a", children: [leaf("a1"), leaf("a2"), leaf("a3")] }, leaf("b")] }];
  const layout = L.tidyLayout(roots, 1);
  assert.equal(layout.byId.has("a1"), false);
  assert.equal(layout.byId.get("a").hidden, 3);
  assert.equal(layout.byId.get("b").hidden, 0);
  assert.equal(layout.depth, 1);
});

test("Fit keeps 48 px margins, never goes under 50%, and collapses a 40-card tree that will not fit", () => {
  assert.equal(L.FIT_MARGIN, 48);
  assert.equal(L.FIT_FLOOR, 0.5);
  assert.equal(L.fitZoom({ x: 0, y: 0, width: 904, height: 100 }, { width: 1000, height: 800 }), 1);
  assert.equal(L.fitZoom({ x: 0, y: 0, width: 1808, height: 100 }, { width: 1000, height: 800 }), 0.5);
  const roots = [{ id: "r", children: [0, 1, 2].map(i => ({ id: "s" + i, children: Array.from({ length: 12 }, (_, j) => leaf(`f${i}.${j}`)) })) }];
  assert.equal(L.tidyLayout(roots).cards.length, 40);
  const plan = L.fitPlan(roots, { width: 1300, height: 760 });
  assert.equal(plan.limit, 1);
  assert.ok(plan.zoom >= 0.6, "fit zoom " + plan.zoom);
  const roomy = L.fitPlan([{ id: "r", children: [leaf("a"), leaf("b")] }], { width: 1300, height: 760 });
  assert.equal(roomy.limit, null);
});

test("1,000 cards lay out in linear work and p95 under 50 ms", () => {
  const roots = tree(1000, 7);
  const sizes = [250, 500, 1000, 2000].map(n => L.tidyLayout(tree(n, 3)).work / n);
  assert.ok(Math.max(...sizes) <= 2.01, "work per card " + sizes.join());
  const times = [];
  for (let i = 0; i < 40; i++) {
    const start = performance.now();
    L.tidyLayout(roots);
    times.push(performance.now() - start);
  }
  times.sort((a, b) => a - b);
  const p95 = times[Math.floor(times.length * 0.95)];
  assert.ok(p95 <= 50, "p95 " + p95.toFixed(2) + " ms");
  console.log("layout 1,000 cards p95 ms", p95.toFixed(3));
});
