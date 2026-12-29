import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { approvalState, itemSays, leaves, openToPress, pressSays } = await load("session/approvalsModel.ts");
const NOW = Date.parse("2026-12-28T12:00:00Z");

test("a held item says when it leaves", () => {
  assert.equal(leaves("2027-01-11T12:00:00Z", NOW), "Leaves for good in 14 days");
  assert.equal(leaves("2026-12-29T11:00:00Z", NOW), "Leaves for good in a day");
  assert.equal(leaves("2026-12-28T11:00:00Z", NOW), "Leaves for good today");
});

test("a part that is left says how much", () => {
  const one = { confirm: "Delete 500", total: 1200, counts: { waiting: 1200 } };
  assert.equal(pressSays(one), "Delete 500");
  assert.equal(pressSays({ ...one, counts: { waiting: 700, held: 500 } }), "Delete the next part (700 left)");
});

test("an item left alone says why, and only an open card can be pressed", () => {
  assert.equal(itemSays({ state: "left_out", note: "Changed since the card" }), "Changed since the card");
  assert.equal(itemSays({ state: "waiting", note: null }), "");
  assert.deepEqual(["waiting", "running", "done", "lapsed"].map((state) => openToPress({ state })), [true, true, false, false]);
  assert.match(approvalState("lapsed"), /nothing was changed/);
});
