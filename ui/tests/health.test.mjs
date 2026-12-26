import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { badge, days, diskSentence, gigabytes, leaves, runLabel, settingsText } = await load("admin/health/model.ts");

test("the badge says a word for every state, not only a colour", () => {
  assert.deepEqual(badge({ health: "healthy", health_label: "Healthy" }, true), { label: "Healthy", tone: "ok" });
  assert.deepEqual(badge({ health: "tidying" }, true), { label: "Tidying", tone: "busy" });
  assert.deepEqual(badge({ health: "needs_you" }, true), { label: "Needs you", tone: "warn" });
  assert.deepEqual(badge({ health: "healthy" }, false), { label: "Offline", tone: "bad" });
  assert.equal(badge(null, true).label, "Connected");
});

test("sizes and times read as words", () => {
  assert.equal(gigabytes(1.1 * 1024 ** 3), "1.1 GB");
  assert.equal(gigabytes(214 * 1024 ** 2), "214 MB");
  assert.equal(gigabytes(null), "0 KB");
  assert.equal(days(150), "about 5 months");
  assert.equal(days(1), "about a day");
  const now = Date.parse("2026-12-26T12:00:00Z");
  assert.equal(leaves("2027-01-04T12:00:00Z", now), "leaves in 9 days");
  assert.equal(leaves("2026-12-26T18:00:00Z", now), "leaves within a day");
  assert.equal(leaves("2026-12-20T00:00:00Z", now), "leaves at the next tidy");
  assert.equal(leaves(null, now), "");
});

test("a disk says what waits only when something waits", () => {
  assert.equal(diskSentence({ level: "ok", days_to_tidy_level: null }), null);
  assert.equal(diskSentence({ level: "ok", days_to_tidy_level: 150 }), "At this pace, it reaches 80% in about 5 months.");
  assert.match(diskSentence({ level: "refuse" }), /New content waits/);
});

test("the button says what it will do", () => {
  assert.equal(runLabel(1.1 * 1024 ** 3, 214 * 1024 ** 2, 14), "Free 1.1 GB and hold 214 MB");
  assert.equal(runLabel(0, 214 * 1024 ** 2, 14), "Hold 214 MB for 14 days");
  assert.equal(runLabel(1024 ** 3, 0, 14), "Free 1.0 GB");
  assert.equal(settingsText({ A: "1m", B: "2m" }), "A=1m\nB=2m");
});
