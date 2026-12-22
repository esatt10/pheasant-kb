import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { badgeFor, collectionState, collectionText, titleFor, trailEventFor } from "../src/collection.mjs";

const ROOT = new URL("../", import.meta.url);
const source = (path) => readFileSync(new URL(path, ROOT), "utf8");

test("the icon is off until collection is on, noticing while it is, and paused when paused", () => {
  const on = { signedIn: true, regionUrl: "https://region.example", collecting: true, now: Date.parse("2026-12-21T10:00:00Z") };
  assert.equal(collectionState({ ...on, signedIn: false }), "off");
  assert.equal(collectionState({ ...on, regionUrl: "" }), "off");
  assert.equal(collectionState({ ...on, collecting: false }), "off");
  assert.equal(collectionState(on), "noticing");
  assert.equal(collectionState({ ...on, paused: true }), "paused");
  assert.equal(collectionState({ ...on, pausedUntil: "2026-12-21T11:00:00Z" }), "paused");
  assert.equal(collectionState({ ...on, pausedUntil: "2026-12-21T09:00:00Z" }), "noticing");
});

test("a starred page shows the star in place of the collection badge", () => {
  assert.equal(badgeFor("off", false), "");
  assert.equal(badgeFor("noticing", false), "•");
  assert.equal(badgeFor("paused", false), "II");
  assert.equal(badgeFor("paused", true), "★");
  assert.equal(badgeFor("unknown", false), "");
});

test("each state has a tooltip and a sentence for the popup", () => {
  assert.match(titleFor("paused"), /paused/);
  assert.match(titleFor("bogus"), /not collecting/);
  assert.equal(collectionText("noticing"), "Noticing the pages you read.");
  assert.equal(collectionText("paused"), "Collection is paused.");
});

test("Not work finds this page's most recent trail event by its address", () => {
  const events = [
    { event_id: "old", url: "https://a.example/p", at: "2026-12-20T08:00:00Z" },
    { event_id: "new", url: "https://a.example/p", at: "2026-12-21T08:00:00Z" },
    { event_id: "other", url: "https://b.example/p", at: "2026-12-21T09:00:00Z" },
  ];
  assert.equal(trailEventFor(events, "https://a.example/p").event_id, "new");
  assert.equal(trailEventFor(events, "https://c.example/"), null);
  assert.equal(trailEventFor(undefined, "https://a.example/p"), null);
});

test("the background pauses through the trail settings and removes the page's event", () => {
  const background = source("src/background.mjs");
  assert.match(background, /regionCall\("PUT", "trail\/settings", \{ paused: Boolean\(paused\) \}\)/);
  assert.match(background, /regionCall\("POST", `trail\/\$\{encodeURIComponent\(event\.event_id\)\}\/remove`\)/);
  assert.match(background, /case "pause":/);
  assert.match(background, /case "notWork":/);
  assert.match(background, /api\.action\.setTitle/);
});

test("the popup offers one-click Pause and Not work beside the state line", () => {
  const popup = source("src/popup.mjs");
  assert.match(popup, /Pause collection/);
  assert.match(popup, /Resume collection/);
  assert.match(popup, /id: "not-work"/);
  assert.doesNotMatch(popup, /<(button|input|select|textarea)[\s>]/);
});
