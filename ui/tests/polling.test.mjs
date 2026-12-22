import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { awaitingFirstAnswer, isRefusal, noteDuration, paced, pollEvery, pollWhile } = await load("api/polling.ts");

test("a client refusal is a refusal, and a transient status is not", () => {
  assert.equal(isRefusal({ status: 400 }), true);
  assert.equal(isRefusal({ status: 422 }), true);
  assert.equal(isRefusal({ status: 404 }), true);
  assert.equal(isRefusal({ status: 408 }), false);
  assert.equal(isRefusal({ status: 429 }), false);
  assert.equal(isRefusal({ status: 500 }), false);
  assert.equal(isRefusal({ status: 503 }), false);
});

test("anything without a numeric status is not a refusal", () => {
  assert.equal(isRefusal(null), false);
  assert.equal(isRefusal(undefined), false);
  assert.equal(isRefusal(new Error("network down")), false);
  assert.equal(isRefusal({ status: "422" }), false);
});

test("a refused panel stops polling whatever its data says", () => {
  const interval = pollWhile((data) => (data?.busy ? 1000 : false));
  assert.equal(interval({ state: { data: { busy: true }, error: { status: 422 } } }), false);
  assert.equal(interval({ state: { data: undefined, error: { status: 403 } } }), false);
});

test("a healthy panel polls at the interval its data asks for", () => {
  const interval = pollWhile((data) => (data?.busy ? 1000 : false));
  assert.equal(interval({ state: { data: { busy: true }, error: null } }), 1000);
  assert.equal(interval({ state: { data: { busy: false }, error: null } }), false);
});

test("a transient failure keeps the panel polling", () => {
  const interval = pollWhile(() => 3000);
  assert.equal(interval({ state: { data: undefined, error: { status: 503 } } }), 3000);
});

test("a panel is waiting only until it has an answer or an error", () => {
  assert.equal(awaitingFirstAnswer({ data: undefined, isError: false }), true);
  assert.equal(awaitingFirstAnswer({ data: undefined, isError: true }), false);
  assert.equal(awaitingFirstAnswer({ data: { sources: [] }, isError: false }), false);
});

test("a poll waits longer than its request takes, and longer still when nobody is there", () => {
  assert.equal(paced(1000), 1000);
  assert.equal(paced(1000, 200), 1000);
  assert.equal(paced(1000, 9000), 27_000);
  assert.equal(paced(1000, 90_000), 60_000);
  assert.equal(paced(1000, 0, true), 15_000);
  assert.equal(paced(8000, 0, true), 32_000);
});

test("a panel's poll reads how long that panel's last request took", () => {
  noteDuration("slow", 5000);
  const state = { data: {}, error: null };
  assert.equal(pollEvery(1000)({ queryHash: "slow", state }), 15_000);
  assert.equal(pollEvery(1000)({ queryHash: "quick", state }), 1000);
});
