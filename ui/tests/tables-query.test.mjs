import test from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const q = await load("sources/tablesQuery.ts");

test("requestFor picks the ask or query route", () => {
  assert.deepEqual(q.requestFor("ask", " count rows "), { path: "/tables/ask", body: { question: "count rows" } });
  assert.deepEqual(q.requestFor("sql", "select count(*) from data"), { path: "/tables/query", body: { sql: "select count(*) from data" } });
});

test("itemLink reads the document cell of a Webset lineage row", () => {
  const row = { cells: [{ name: "item_id", value: "wi_1" }, { name: "document", value: "items/company/co-1-wi-1.md" }] };
  assert.equal(q.itemLink(row), "items/company/co-1-wi-1.md");
  assert.equal(q.itemLink({ cells: [{ name: "region", value: "east" }] }), null);
  assert.equal(q.itemLink({ cells: [{ name: "document", value: "" }] }), null);
  assert.equal(q.itemLink({ cells: [{ name: "document", value: "items/../secret" }] }), null);
  assert.equal(q.itemLink({ cells: [{ name: "document", value: "/etc/passwd" }] }), null);
});

test("isWebset marks only exa_webset tables", () => {
  assert.equal(q.isWebset({ origin: "exa_webset" }), true);
  assert.equal(q.isWebset({}), false);
  assert.equal(q.isWebset({ origin: "other" }), false);
});
