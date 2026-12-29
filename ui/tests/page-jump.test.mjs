import assert from "node:assert/strict";
import test from "node:test";
import { failed } from "../src/api/failure.ts";
import { current, isLong, named, place } from "../src/shell/pageJumpModel.ts";

test("only a page of two screens or more gets the control", () => {
  assert.equal(isLong({ scrollHeight: 1999, clientHeight: 1000 }), false);
  assert.equal(isLong({ scrollHeight: 2000, clientHeight: 1000 }), true);
  assert.equal(isLong({ scrollHeight: 500, clientHeight: 0 }), false);
});

test("it sits beside a centred page when there is room, and inside it when there is not", () => {
  const main = { left: 200, right: 1440, bottom: 900 };
  assert.deepEqual(place({ left: 320, right: 1320, bottom: 900 }, main, true), { x: 1328, y: 888 });
  assert.deepEqual(place({ left: 0, right: 360, bottom: 690 }, { left: 0, right: 360, bottom: 690 }, true), { x: 300, y: 678 });
  assert.deepEqual(place({ left: 200, right: 800, bottom: 900 }, main, false), { x: 740, y: 888 });
});

test("the section on screen is the last one passed", () => {
  assert.equal(current([0, 400, 900], 450), 1);
  assert.equal(current([100, 400], 20), -1);
});

test("a long question is cut to one readable line", () => {
  assert.equal(named("  What\n is   it "), "What is it");
  assert.equal(named("x".repeat(90)).length, 70);
});

test("a server that is away is said in words, never as a bare number", () => {
  for (const status of [502, 503, 504]) assert.match(failed({ status, statusText: "" }), /not answering/);
  assert.equal(failed({ status: 404, statusText: "Not Found" }), "404 Not Found");
});
