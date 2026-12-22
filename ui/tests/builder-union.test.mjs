import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { unionPlan, unionRequest } = await load("pages/builderUnion.ts");
const whole = (kb, include = true) => ({ include, selector: { type: "kb", kb } });

test("a union link names each knowledge base once", () => {
  assert.deepEqual(unionRequest(" a, b,,a "), ["a", "b"]);
  assert.deepEqual(unionRequest(null), []);
});

test("only knowledge bases the person can see are added, and none twice", () => {
  assert.deepEqual(unionPlan(["a", "secret"], ["a", "b"], []), { add: ["a"], unavailable: 1 });
  assert.deepEqual(unionPlan(["a", "b"], ["a", "b"], [whole("a")]), { add: ["b"], unavailable: 0 });
  assert.deepEqual(unionPlan(["a"], ["a"], [whole("a", false)]), { add: ["a"], unavailable: 0 });
});
