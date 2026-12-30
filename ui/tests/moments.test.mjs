import { test } from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const { clock, readClock, placeLabel, timed, momentAt, skipTo, sponsorSays, offerSays, isPattern, addressesIn, videoFile } = await load("browser/moments.ts");

const ad = { start_ms: 40_000, end_ms: 70_000, sponsor: "Brightloaf", certainty: 0.95, mark: "sure", by: "pheasant" };

test("times are said and read the same way", () => {
  for (const [ms, said] of [[0, "0:00"], [83_000, "1:23"], [3_723_000, "1:02:03"]]) {
    assert.equal(clock(ms), said);
    assert.equal(readClock(said), ms);
  }
  assert.equal(readClock("90"), 90_000);
  assert.equal(readClock("soon"), null);
});

test("a chip says the page, slide or time it opens at", () => {
  assert.equal(placeLabel({ kind: "page", page: 4 }), "p. 4");
  assert.equal(placeLabel({ kind: "slide", page: 2 }), "slide 2");
  assert.equal(placeLabel({ kind: "moment", start_ms: 760_000, end_ms: 800_000 }), "12:40");
  assert.equal(placeLabel(undefined), null);
});

test("the words follow the player", () => {
  const units = timed([{ start_ms: 60_000 }, { start_ms: 0 }, { page: 1 }, { start_ms: 0, about: true }]);
  assert.deepEqual(units.map((unit) => unit.start_ms), [0, 60_000]);
  assert.equal(momentAt(units, 59_999), 0);
  assert.equal(momentAt(units, 60_000), 1);
});

test("only a sure sponsor part is skipped, and only from inside it", () => {
  assert.equal(skipTo([ad], 39_999), null);
  assert.equal(skipTo([ad], 40_000), 70_000);
  assert.equal(skipTo([ad], 70_000), null);
  assert.equal(skipTo([{ ...ad, mark: "unsure" }], 50_000), null);
});

test("a sponsor mark names its sponsor and how sure it is", () => {
  assert.equal(sponsorSays(ad), "Sponsor: Brightloaf, 95% sure");
  assert.equal(sponsorSays({ ...ad, mark: "cleared", by: "person" }), "Put back by a person, used in answers");
});

test("an offer says what is kept, its length and its cost", () => {
  const said = offerSays({ says: "A link card.", duration_ms: 95_000, estimate: { minutes: 1.6, dollars: 0.004, exact: false } });
  assert.equal(said, "A link card. 1:35 long. Reading it costs under $0.01, guessed from its size.");
  assert.equal(offerSays({ says: "No.", estimate: null }), "No.");
});

test("a video address with a question mark is an address, not a pattern", () => {
  assert.equal(isPattern("https://www.youtube.com/watch?v=abc"), false);
  assert.equal(isPattern("/workspace/clients/*"), true);
});

test("links pasted side by side are several addresses, and a path with spaces is one", () => {
  assert.deepEqual(addressesIn("https://a.example/v?x=1 https://b.example/v.mp4\n"), ["https://a.example/v?x=1", "https://b.example/v.mp4"]);
  assert.deepEqual(addressesIn("C:/My Files/show notes\nhttps://a.example"), ["C:/My Files/show notes", "https://a.example"]);
  assert.deepEqual(addressesIn("  \n"), []);
});

test("a video's document names the file to open", () => {
  assert.deepEqual(videoFile("file:kb~videos:a.example/Fire: door.mp4:branch=none"), { source: "kb~videos", path: "a.example/Fire: door.mp4" });
  assert.equal(videoFile("chunk:x"), null);
});
