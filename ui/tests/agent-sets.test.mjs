import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { draftOf, rawOf, moved, without, problemOf, needsSays, mayNotSay, stepSays, stepNotes, whoseSays, emptyStep, asText } = await load("sets/model.ts");

const step = (n, more = {}) => ({ n, do: "a.b", does: `Do ${n}`, values: {}, with: [], after: [], goes_on: false, level: 3, cost: null, undo: null, right: "sources.manage", allowed: true, ...more });
const held = (more = {}) => ({
  name: "Refresh", about: "", tab: "gtm", origin: "mine", owner: "ana", shared_with: null, blanks: [], not_allowed: [], problem: null, runs: 0,
  steps: [
    step(1, { do: "gtm.refresh_company", values: { company: "{company}" } }),
    step(2, { do: "wiki.keep", values: { pages: ["a", "b"], limit: 3 }, after: [1], goes_on: true }),
  ],
  ...more,
});

test("opening a set and saving it unchanged gives the same steps", () => {
  assert.deepEqual(rawOf(draftOf(held())), [
    { do: "gtm.refresh_company", company: "{company}" },
    { do: "wiki.keep", pages: ["a", "b"], limit: 3, after: [1], if_fails: "go on" },
  ]);
});

test("a changed field keeps the shape it had, and an empty one is left out", () => {
  const draft = draftOf(held());
  draft.steps[1].fields.pages = "a, c , ";
  draft.steps[1].fields.limit = "";
  draft.steps[0].fields.note = " hello ";
  assert.deepEqual(rawOf(draft), [
    { do: "gtm.refresh_company", company: "{company}", note: "hello" },
    { do: "wiki.keep", pages: ["a", "c"], after: [1], if_fails: "go on" },
  ]);
  assert.equal(asText({ a: 1 }), '{"a":1}');
});

test("moving and removing steps never leaves one waiting for a later or missing one", () => {
  const { steps } = draftOf(held());
  const swapped = moved(steps, 1, -1);
  assert.deepEqual(swapped.map((one) => one.do), ["wiki.keep", "gtm.refresh_company"]);
  assert.ok(swapped.every((one) => !one.after.length));
  assert.deepEqual(without(steps, steps[0].key)[0].after, []);
  assert.equal(moved(steps, 0, -1), steps);
});

test("a set says what is missing before it can be saved", () => {
  assert.equal(problemOf(draftOf(null)), "Give the set a name.");
  assert.equal(problemOf({ name: "x", about: "", tab: "", steps: [emptyStep()] }), "Choose what step 1 does.");
  assert.equal(problemOf(draftOf(held())), null);
});

test("a set says whose it is, what it needs and what you may not do", () => {
  assert.equal(whoseSays(held()), "Yours. Only you see it");
  assert.equal(whoseSays(held({ shared_with: "Q3" })), "Yours, shared with everyone who can open Q3");
  assert.equal(whoseSays(held({ origin: "shared" })), "Shared by ana");
  assert.match(needsSays(held({ blanks: [{ name: "company", label: "company", from: "page" }] })), /open company, or name it/);
  assert.match(needsSays(held({ blanks: [{ name: "failed_sources", label: "every source that failed", from: "itself" }] })), /^Finds every source that failed by itself/);
  assert.equal(needsSays(held()), null);
  assert.equal(mayNotSay(held({ not_allowed: [2] })), "You may not do step 2. It needs the right sources.manage.");
  assert.equal(stepSays(step(1, { with: [{ label: "Company", value: "the open company" }] })), "Do 1: the open company");
  assert.equal(stepNotes(step(2, { after: [1], cost: "uses paid models" })), "when 1 has finished · uses paid models");
});
