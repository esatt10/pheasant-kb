import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { expiresIn } = await load("util/expiresIn.ts");
const now = Date.parse("2026-12-12T12:00:00Z");
const after = (hours) => new Date(now + hours * 3_600_000).toISOString();

test("a knowledge base that never expires says nothing", () => {
  assert.equal(expiresIn(null, now), null);
  assert.equal(expiresIn("not a date", now), null);
});

test("an expiry reads in hours under a day and days after", () => {
  assert.equal(expiresIn(after(0.5), now), "within the hour");
  assert.equal(expiresIn(after(5), now), "in 5 hours");
  assert.equal(expiresIn(after(30), now), "tomorrow");
  assert.equal(expiresIn(after(24 * 14), now), "in 14 days");
});

test("an expiry already passed reads as now, never as negative time", () => {
  assert.equal(expiresIn(after(-3), now), "now");
});
