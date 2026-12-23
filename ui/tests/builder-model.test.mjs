import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const m = await load("builder/model.ts");
const doc = (path, source = "guides") => ({ id: `${source}:${path}`, source, path });
const docs = [doc("a.md"), doc("ops/run.md"), doc("ops/deep/x.md"), doc("ops-old/y.md"), doc("b.txt", "notes")];
const held = (picks) => docs.filter((d) => m.included(picks, d)).map((d) => d.path);

function applied(expression) {
  const pick = (selector, all) => {
    if (selector.type === "leaf") return all;
    if (selector.type === "source") return all.filter((d) => d.source === selector.source);
    if (selector.type === "folder") return all.filter((d) => d.source === selector.source && d.path.startsWith(`${selector.folder}/`));
    return all.filter((d) => selector.files.some((f) => f.id === d.id && f.path === d.path));
  };
  const kept = new Set();
  for (const { include, selector } of expression.items[0].rules ?? [])
    for (const d of pick(selector, docs)) include ? kept.add(d.path) : kept.delete(d.path);
  return docs.filter((d) => kept.has(d.path)).map((d) => d.path);
}

test("a folder pick covers what is under it and never a similarly named folder", () => {
  const picks = m.setPick({}, { level: "folder", source: "guides", path: "ops" }, true);
  assert.deepEqual(held(picks), ["ops/run.md", "ops/deep/x.md"]);
});

test("every sequence of clicks means the same to the canvas and to the server's rules", () => {
  const targets = [
    { level: "kb" },
    { level: "source", source: "guides" },
    { level: "folder", source: "guides", path: "ops" },
    { level: "folder", source: "guides", path: "ops/deep" },
    m.fileTarget(docs[1]),
    m.fileTarget(docs[2]),
    m.fileTarget(docs[4]),
  ];
  let seed = 7;
  const next = (n) => (seed = (seed * 1103515245 + 12345) % 2147483648) % n;
  for (let run = 0; run < 400; run++) {
    let picks = {};
    for (let step = 0; step < 6; step++) picks = m.setPick(picks, targets[next(targets.length)], next(2) === 1);
    const links = m.withPicks({}, "kb", picks);
    const expression = m.toExpression(links);
    assert.deepEqual(applied(expression), held(picks));
    const back = m.fromExpression(expression);
    assert.ok(m.sameLinks(back, links));
    assert.ok(m.sameLinks(m.fromRules(m.toRules(links)), links));
  }
});

test("ticking a parent clears the exceptions beneath it", () => {
  let picks = m.setPick({}, { level: "kb" }, true);
  picks = m.setPick(picks, { level: "folder", source: "guides", path: "ops" }, false);
  picks = m.setPick(picks, m.fileTarget(docs[1]), true);
  assert.deepEqual(held(picks), ["a.md", "ops/run.md", "ops-old/y.md", "b.txt"]);
  assert.equal(m.describePicks(picks), "everything + 1 file except 1 folder");
  picks = m.setPick(picks, { level: "source", source: "guides" }, true);
  assert.ok(m.isWhole(picks));
});

test("search results are picked as files, whatever their folder already says", () => {
  let picks = m.setPick({}, { level: "folder", source: "guides", path: "ops" }, true);
  picks = m.setFiles(picks, [docs[0], docs[1]], true);
  assert.deepEqual(held(picks), ["a.md", "ops/run.md", "ops/deep/x.md"]);
  assert.equal(Object.keys(picks).length, 2);
  picks = m.setFiles(picks, [docs[0], docs[1]], false);
  assert.deepEqual(held(picks), ["ops/deep/x.md"]);
});

test("a selection this view cannot draw is reported, never guessed at", () => {
  const leaf = { type: "leaf", kb: "kb" };
  assert.equal(m.fromExpression({ type: "union", items: [{ type: "taxonomy", input: leaf, path: ["A"] }] }), null);
  assert.equal(m.fromExpression({ type: "ref", id: "other" }), null);
  const folder = { type: "folder", input: leaf, source: "guides", folder: "ops" };
  assert.equal(m.fromExpression({ type: "union", items: [leaf, { type: "rules", rules: [{ include: false, selector: folder }] }] }), null);
  const union = m.fromExpression({ type: "union", items: [leaf, { type: "leaf", kb: "two" }] });
  assert.deepEqual(Object.keys(union), ["kb", "two"]);
});

test("wildcards match names or paths, and plain words match anywhere", () => {
  const find = (query) => docs.filter(m.nameMatcher("kb", query)).map((d) => d.path);
  assert.deepEqual(find("*.md"), ["a.md", "ops/run.md", "ops/deep/x.md", "ops-old/y.md"]);
  assert.deepEqual(find("ops/*"), ["ops/run.md"]);
  assert.deepEqual(find("ops/**"), ["ops/run.md", "ops/deep/x.md"]);
  assert.deepEqual(find("guides/**/x.*"), ["ops/deep/x.md"]);
  assert.deepEqual(find("OPS run"), ["ops/run.md"]);
  assert.deepEqual(find("*.txt, a.md"), ["a.md", "b.txt"]);
  assert.deepEqual(find("a+(b"), []);
  assert.equal(m.nameMatcher("kb", "  "), null);
});

test("the tree holds each source, folder and file once, folders first", () => {
  const tree = m.buildTree("kb", [...docs, { id: "p", source: "kb~own", path: "z.md" }]);
  assert.deepEqual(tree.map((n) => [n.name, n.docs.length]), [["guides", 4], ["notes", 1], ["own", 1]]);
  assert.deepEqual(tree[0].children.map((n) => n.name), ["ops", "ops-old", "a.md"]);
});

test("a typed name becomes one the region can open", () => {
  assert.equal(m.modelId("  Launch Plan: Café 2 "), "launch-plan-cafe-2");
  assert.match(m.nameProblem("Launch plan", ["launch-plan"]), /already exists/);
  assert.match(m.nameProblem("a!", []), /at least 3/);
  assert.equal(m.nameProblem("Launch plan", []), null);
});

test("zooming keeps the point under the pointer still, inside its limits", () => {
  const view = { x: 40, y: 10, k: 1 };
  const at = { x: 300, y: 200 };
  const near = m.zoomAt(view, at, 1.5);
  assert.ok(Math.abs((at.x - near.x) / near.k - (at.x - view.x) / view.k) < 1e-9);
  assert.equal(m.zoomAt(view, at, 100).k, m.ZOOM.max);
  assert.equal(m.zoomAt(view, at, 0.001).k, m.ZOOM.min);
});

test("picks past the server's limits are refused in words", () => {
  const many = Array.from({ length: m.MAX_FILES + 1 }, (_, i) => doc(`f/${i}.md`));
  assert.match(m.limitProblem({ kb: m.setFiles({}, many, true) }), /Pick folders/);
  let picks = {};
  for (let i = 0; i <= m.MAX_RULES; i++) picks = m.setPick(picks, { level: "folder", source: "guides", path: `d${i}` }, true);
  assert.match(m.limitProblem({ kb: picks }), /parent folder/);
  assert.equal(m.limitProblem({ kb: m.WHOLE }), null);
});

test("arranging leaves cards where they were put and never overlaps the rest", () => {
  const placed = m.arrange(["a", "b", "c"], [{ id: "x", kbs: ["c"] }, { id: "y", kbs: [] }], { "kb:b": { x: 9, y: 900 } });
  assert.deepEqual(placed["kb:b"], { x: 9, y: 900 });
  assert.ok(placed["kb:a"].y < placed["kb:c"].y);
  assert.ok(placed["model:y"].y >= placed["model:x"].y + m.modelHeight(1));
});
