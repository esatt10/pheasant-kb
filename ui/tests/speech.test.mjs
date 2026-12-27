import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { readChoices } = await load("speech/choices.ts");

test("reading answers aloud is off until someone turns it on", () => {
  assert.deepEqual(readChoices(null), { speed: 1, voice: null, readAnswers: false });
  assert.deepEqual(readChoices("not json"), { speed: 1, voice: null, readAnswers: false });
});

test("a kept choice comes back and an unknown speed does not", () => {
  assert.deepEqual(readChoices('{"speed":1.25,"voice":"warm-1","readAnswers":true}'), { speed: 1.25, voice: "warm-1", readAnswers: true });
  assert.equal(readChoices('{"speed":40}').speed, 1);
});
