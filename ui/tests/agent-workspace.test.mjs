import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { baseOf, localName, citedBases, keep, tagged, whereOf, unfinished, KEPT_TURNS } = await load("agent/workspaceModel.ts");
const names = { home: "Home", q3: "Q3 launch" };
const cite = (index, source_id, more = {}) => ({ index, source_id, title: `t${index}`, snippet: "", used: true, ...more });

test("a source says which knowledge base it is in", () => {
  assert.equal(baseOf("q3~docs", "home"), "q3");
  assert.equal(baseOf("docs", "home"), "home");
  assert.equal(baseOf(null, "home"), "home");
  assert.equal(localName("q3~docs"), "docs");
});

test("an answer's sources are grouped by knowledge base, used ones first", () => {
  const answer = { citations: [cite(1, "docs"), cite(2, "q3~docs"), cite(3, "docs", { used: false }), cite(4, null, { type: "web_page" })] };
  const found = citedBases(answer, names, "home").map((one) => [one.name, one.citations.map((c) => c.index)]);
  assert.deepEqual(found, [["Home", [1]], ["Q3 launch", [2]], ["The web", [4]]]);
  const none = { citations: [cite(1, "docs", { used: false })] };
  assert.equal(citedBases(none, names, "home").length, 1);
});

test("what a card turns into stays in the card's knowledge base", () => {
  const card = { type: "card", knowledge_base: "q3", knowledge_base_name: "Q3 launch" };
  assert.deepEqual(tagged(card, [{ type: "text", text: "Saved." }]), [
    { knowledge_base: "q3", knowledge_base_name: "Q3 launch", type: "text", text: "Saved." },
  ]);
  assert.deepEqual(tagged({ type: "text", text: "a" }, [{ type: "text", text: "b" }]), [{ type: "text", text: "b" }]);
  assert.equal(whereOf(card), "Q3 launch");
  assert.equal(whereOf({ ...card, type: "text" }), null);
});

test("a stored conversation is checked, and its length is bounded", () => {
  assert.equal(keep(null), null);
  assert.equal(keep({ id: 3, turns: [] }), null);
  const turns = Array.from({ length: KEPT_TURNS + 5 }, (_, at) => ({ id: String(at), question: "q" }));
  const held = keep({ id: "a", turns: [...turns, null, {}], draft: 4 });
  assert.equal(held.turns.length, KEPT_TURNS);
  assert.equal(held.draft, "");
  assert.ok(unfinished(held.turns[0]) && !unfinished({ ...held.turns[0], error: "x" }) && !unfinished(undefined));
});
