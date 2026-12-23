import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { badgeLine, canAllow, endLine, leftOutLine, modelLine, needsAttention, nextLine, placeBody, shareSummary, size, statusAction } = await load("packs/words.ts");
const { trustChips } = await load("chat/trustModel.ts");

test("a held source offers Allow only when nobody else owns it", () => {
  const held = { source: "drive", code: "ORIGIN_NEEDS_APPROVAL", reason: "read through a sign-in" };
  assert.equal(canAllow(held), true);
  assert.equal(canAllow({ ...held, owner: "olga@example.com" }), false);
  assert.equal(canAllow({ ...held, code: "ORIGIN_NOT_SHAREABLE" }), false);
});

test("what stays here says why, how much and whether its owner was asked", () => {
  const line = leftOutLine({ code: "ORIGIN_NEEDS_APPROVAL", reason: "its owner has not agreed", documents: 3, request: "waiting" });
  assert.equal(line, "Its owner has not agreed (3 documents) · asked, waiting");
});

test("the next step names who takes it", () => {
  assert.equal(nextLine({ action: "ask the owner of each part", who: ["a@x.com", "b@x.com"] }), "Ask the owner of each part (a@x.com, b@x.com)");
  assert.equal(nextLine({ action: "wait", who: "nobody" }), "Wait");
  assert.equal(nextLine(null), null);
});

test("a preview says what the opener's own model costs", () => {
  assert.match(modelLine({ usable: false, match: false, to_embed: 0, passages: 9 }), /^Text only/);
  assert.match(modelLine({ usable: true, match: true, to_embed: 0, passages: 9 }), /works here as it is/);
  assert.match(modelLine({ usable: true, match: false, to_embed: 1200, passages: 1200, cost_usd: 0.05 }), /1,200 passages .*about \$0\.05/);
});

test("an attached place is a folder or addresses", () => {
  assert.deepEqual(placeBody(" /data/docs "), { path: "/data/docs" });
  assert.deepEqual(placeBody("https://a.com/1, https://a.com/2"), { urls: ["https://a.com/1", "https://a.com/2"] });
});

test("a source sums up both of its settings", () => {
  const yes = { allowed: true };
  const no = { allowed: false };
  assert.equal(shareSummary({ pack: yes, serve: yes }), "Sharing: packs and serving");
  assert.equal(shareSummary({ pack: no, serve: yes }), "Sharing: serving only");
  assert.equal(shareSummary({ pack: no, serve: no }), "Sharing: stays here");
});

test("sizes read in the unit a person expects", () => {
  assert.deepEqual([size(900), size(2048), size(5 * 1024 ** 2), size(3 * 1024 ** 3)], ["900 B", "2 KB", "5.0 MB", "3.0 GB"]);
});

test("an answer says when a part was not searched by meaning, and stays quiet otherwise", () => {
  const answer = { answer: "x", mode: "llm", citations: [] };
  assert.equal(trustChips(answer, 0).some((chip) => chip.key === "coverage"), false);
  const chip = trustChips(
    { ...answer, coverage: { meaning: "none", keyword: "full", graph: "full", parts: [{ knowledge_base: "kiln", status: "text only", note: "keyword only" }] } },
    0,
  ).find((entry) => entry.key === "coverage");
  assert.equal(chip.label, "Keyword search only");
  assert.equal(chip.title, "kiln: keyword only");
});

test("an opened pack says how it is held and which version answers", () => {
  assert.equal(badgeLine({ mode: "subscribe", status: "ready", version: 3 }), "Subscribed · version 3");
  assert.equal(badgeLine({ mode: "mount", status: "ready" }), "Mounted · read-only");
  assert.equal(badgeLine({ mode: "copy", status: "ready" }), "Opened from a pack");
  assert.equal(needsAttention({ mode: "subscribe", status: "ready" }), false);
  assert.equal(needsAttention({ mode: "subscribe", status: "update ready" }), true);
});

test("a status offers the one button that moves it on", () => {
  assert.deepEqual(statusAction("update ready").action, { action: "update" });
  assert.deepEqual(statusAction("update held").action, { action: "update", accept_worse: true });
  assert.deepEqual(statusAction("stale").action, { action: "check" });
  for (const status of ["ready", "ended", "updating", "key withdrawn"]) assert.equal(statusAction(status), null);
});

test("the end of a subscription is said before it is opened", () => {
  assert.match(endLine("2027-06-30", "lock"), /2027.*then it closes/);
  assert.match(endLine("2027-06-30", "frozen"), /stays without updates/);
});
