import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { builderHref, builtActions, compositionSummary, isComposed, isReadOnlySource, originsLine, savedMessage, readOnlyActions, selectorLabel } = await load("sources/composed.ts");

test("only a composition or a read-only knowledge base is treated as composed", () => {
  assert.equal(isComposed(null), false);
  assert.equal(isComposed(undefined), false);
  assert.equal(isComposed({ kind: "configured" }), false);
  assert.equal(isComposed({ kind: "composed" }), true);
  assert.equal(isComposed({ kind: "task", read_only: true }), true);
  assert.equal(isComposed({ kind: "configured", read_only: false }), false);
});

test("Open in Builder names the knowledge base and encodes it", () => {
  assert.equal(builderHref("launch"), "/builder?built=launch");
  assert.equal(builderHref("launch team/x"), "/builder?built=launch%20team%2Fx");
});

test("the composition summary counts files and names the revision", () => {
  assert.equal(compositionSummary({ file_count: 4, revision: 1 }), "4 files · revision 1");
  assert.equal(compositionSummary({ file_count: 1, revision: null }), "1 file");
  assert.equal(compositionSummary({}), "0 files");
});

test("origins read as a list, and an empty set says so", () => {
  assert.equal(originsLine(["delivery", "engineering"]), "delivery, engineering");
  assert.equal(originsLine([]), "no origins");
  assert.equal(originsLine(undefined), "no origins");
});

test("a selector reads as its fields", () => {
  assert.equal(selectorLabel({ type: "source", name: "engineering~docs" }), "type source · name engineering~docs");
  assert.equal(selectorLabel({ paths: ["a", "b"] }), 'paths ["a","b"]');
});

test("read-only sources keep only the actions that write nothing", () => {
  const items = [
    { id: "browse" },
    { id: "export" },
    { id: "edit", permission: "sources.manage" },
    { id: "remove", permission: "sources.manage" },
  ];
  assert.deepEqual(readOnlyActions(items, true).map((item) => item.id), ["browse", "export"]);
  assert.deepEqual(readOnlyActions(items, false).map((item) => item.id), ["browse", "export", "edit", "remove"]);
});

test("only what a built knowledge base holds itself can be changed in it", () => {
  assert.equal(isReadOnlySource(false, {}), false);
  assert.equal(isReadOnlySource(true, { owned: true }), false);
  assert.equal(isReadOnlySource(true, {}), true);
  assert.equal(isReadOnlySource(true, undefined), true);
  const items = ["browse", "edit", "sync-full", "promote", "disable", "remove"].map((id) => ({ id }));
  assert.deepEqual(builtActions(items, true).map((item) => item.id), ["browse", "sync-full", "remove"]);
  assert.equal(builtActions(items, false).length, items.length);
});

test("a save names the place it went to", () => {
  assert.equal(savedMessage("Report saved", "launch~artifacts"), "Report saved to launch~artifacts");
  assert.equal(savedMessage("Report saved", null), "Report saved");
});
