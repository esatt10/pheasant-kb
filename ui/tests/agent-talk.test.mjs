import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { changesState, onlyAQuestion, toldToAgent, previousOf, recentOf, settled, settledSays } = await load("agent/talkModel.ts");
const { everyDay, markedSays, pagesOf, valueSays } = await load("learning/model.ts");

const cited = (path, more = {}) => ({ used: true, source_id: "docs", relative_path: path, ...more });

test("the last answer goes along, with only the pages it used", () => {
  const answer = { question: "How big?", answer: "1,200 [1]", citations: [cited("a.md"), cited("a.md"), cited("b.md", { used: false }), cited(null)] };
  const turns = [{ id: "1", question: "How big?", answerId: "a1", answer }, { id: "2", question: "status", talk: { intent: "status", parts: [] } }];
  assert.deepEqual(previousOf(turns), { question: "How big?", answer: "1,200 [1]", answer_id: "a1", documents: [{ source: "docs", path: "a.md" }] });
  assert.equal(previousOf([]), null);
  assert.equal(pagesOf(answer).length, 1);
});

test("a keyword or a long text is always a question", () => {
  assert.ok(onlyAQuestion("@table refunds") && onlyAQuestion("x".repeat(5000)));
  assert.ok(!onlyAQuestion("Archive Q3 launch") && !onlyAQuestion("@agent tidy up"));
});

test("in Ask a message starts the agent only with @agent, or as the reply to what it asked", () => {
  const answered = [{ id: "1", question: "How big?", answer: { answer: "1,200" } }];
  for (const text of ["Archive Q3 launch", "What's ready?", "@table refunds", "That's wrong, it is 500", "mail @agent now"]) {
    assert.ok(!toldToAgent(text, []) && !toldToAgent(text, answered), text);
  }
  assert.ok(toldToAgent("@agent archive Q3 launch", []) && toldToAgent("@Agent tidy up", answered));
  assert.ok(!toldToAgent(`@agent ${"x".repeat(5000)}`, []));
  const asked = [{ id: "1", question: "@agent archive it", talk: { intent: "ask", parts: [] } }];
  assert.ok(toldToAgent("Q3 launch", asked) && !toldToAgent("@table refunds", asked));
  assert.ok(!toldToAgent("Q3 launch", [...asked, ...answered]));
});

test("only words that change something refresh the other pages", () => {
  assert.ok(changesState("pause") && changesState("use"));
  assert.ok(!changesState("ready") && !changesState("question"));
});

test("a card that was acted on is replaced by its outcome and the rest stays", () => {
  const card = { type: "item", item: { id: "p1", title: "Fix" } };
  const after = settled([{ type: "text", text: "One" }, card, { type: "link", label: "All" }], 1, [{ type: "text", text: settledSays("Fix", "use") }]);
  assert.deepEqual(after.map((part) => part.text ?? part.label), ["One", "Done: Fix", "All"]);
});

test("days without use are drawn as empty days", () => {
  const days = everyDay([{ day: "2026-12-02", found: 3, cited: 1, opened: 0 }], "2026-12-01", "2026-12-04T10:00:00Z");
  assert.deepEqual(days.map((row) => row.found), [0, 3, 0, 0]);
});

test("a mark says what happens to its web pages", () => {
  assert.equal(markedSays(0), "Marked unanswered.");
  assert.match(markedSays(1), /One web page found for it is not kept/);
  assert.equal(valueSays(["a", "b"]), "a, b");
  assert.equal(valueSays(null), "nothing yet");
});

test("a short reply goes with what the app asked before it", () => {
  const turns = [{ id: "1", question: "Archive it", talk: { intent: "ask", parts: [{ type: "text", text: "Which one?" }, { type: "choices", options: [{ label: "Q3", say: "Archive Q3" }] }] } }];
  assert.deepEqual(recentOf(turns), [{ said: "Archive it", replied: "Which one?. Q3", asked: true }]);
});
