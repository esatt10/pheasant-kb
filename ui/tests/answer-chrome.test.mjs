import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { captureLabel, trustChips, ago, settingsLabel, howSummary, receiptHeader, WEB_CHOICES, webChoice, webHint, webRequest, MOBILE_TRUST_CHIPS } = await load("chat/trustModel.ts");

const now = Date.parse("2026-12-14T12:00:00Z");
const cite = (index, path, used = true, source = "docs") => ({
  index, title: path, relative_path: path, source_id: source, snippet: "", used,
});
const answer = (over = {}) => ({
  question: "q", answer: "a", mode: "llm", provider: "openai", model: "gpt", credential_source: null,
  error: null, citations: [], facts: [], focus_node_ids: [], search_mode: "hybrid", counts: {}, ...over,
});

test("the trust line counts the passages used and the documents they come from", () => {
  const chips = trustChips(answer({ citations: [cite(1, "a.md"), cite(2, "a.md"), cite(3, "b.md"), cite(4, "c.md", false)] }), now);
  assert.equal(chips[0].key, "evidence");
  assert.equal(chips[0].label, "3 passages · 2 sources");
});

test("freshness reads the newest cited document", () => {
  const chips = trustChips(answer({
    citations: [cite(1, "a.md")],
    freshness: { newest_visible_at: "2026-12-14T11:59:48Z", newest_source: "docs", newest_path: "a.md", oldest_visible_at: "2026-12-01T00:00:00Z", documents: 1 },
  }), now);
  assert.deepEqual(chips.map((c) => c.label), ["1 passage · 1 source", "Indexed 12 s ago"]);
});

test("evidence that is in no index yet is labelled, not left unlabelled", () => {
  const blank = { newest_visible_at: null, newest_source: null, newest_path: null, oldest_visible_at: null, documents: 0 };
  const live = trustChips(answer({ citations: [cite(1, "https://example.com/a")], freshness: { ...blank, live: 1 } }), now);
  assert.equal(live.find((c) => c.key === "freshness")?.label, "Read live");
  const unknown = trustChips(answer({ citations: [cite(1, "a.md")], freshness: { ...blank, live: 0 } }), now);
  assert.equal(unknown.find((c) => c.key === "freshness")?.label, "Index time unknown");
});

test("empty retrieval has a single gap and unknown freshness", () => {
  assert.deepEqual(trustChips(answer({}), now).map((c) => c.key), ["gap", "freshness"]);
  assert.ok(!trustChips(answer({ citations: [cite(1, "a.md")] }), now).some((c) => c.key === "gap"));
  assert.deepEqual(trustChips(answer({ mode: "inventory" }), now).map((c) => c.key), ["index", "freshness"]);
  assert.deepEqual(trustChips(answer({ mode: "remove" }), now), []);
});

test("verification and disagreements are named, in that order", () => {
  const chips = trustChips(answer({
    citations: [cite(1, "a.md")],
    verification: { by: "Dana", at: "", until: null, state: "verified", version: 1, lapsed_at: null, reason: null },
    conflicts: { mode: "on", checked: 2, judged: 2, reused: 0, pairs: [{}, {}] },
  }), now);
  assert.deepEqual(chips.map((c) => c.label), ["1 passage · 1 source", "Index time unknown", "Verified by Dana", "2 disagreements"]);
  assert.equal(chips[3].tone, "warn");
  assert.ok(chips.length <= MOBILE_TRUST_CHIPS + 1);
});

test("partial citations and material gaps stay together on phones", () => {
  for (const flag of [{ counts: { insufficient_evidence: true } }, { termination_reason: "insufficient_evidence" }, { insufficient_evidence: true }]) {
    const chips = trustChips(answer({
      ...flag, citations: [cite(1, "a"), cite(2, "b")],
      verification: { state: "verified", by: "Dana" }, conflicts: { pairs: [{}] },
    }), now);
    assert.deepEqual(chips.slice(0, MOBILE_TRUST_CHIPS).map(c => c.key),
      ["evidence", "gap", "freshness", "disagreements"]);
    assert.equal(chips.find(c => c.key === "gap").label, "Insufficient evidence");
    assert.equal(chips[4].key, "verified");
    assert.equal(trustChips(answer(flag), now).filter(c => c.key === "gap").length, 1);
  }
});

test("ages read in words", () => {
  assert.equal(ago("2026-12-14T11:59:58Z", now), "just now");
  assert.equal(ago("2026-12-14T11:56:00Z", now), "4 min ago");
  assert.equal(ago("2026-12-14T09:00:00Z", now), "3 h ago");
  assert.equal(ago("2026-12-09T12:00:00Z", now), "5 d ago");
  assert.equal(ago("2026-12-14T12:00:30Z", now), "just now");
  assert.equal(ago(null, now), null);
});

test("the settings chip says the defaults too, and no longer names the model", () => {
  assert.equal(settingsLabel({ depth: null, sources: [], web: "default" }), "Auto length · all sources · web: default");
  assert.equal(settingsLabel({ depth: "long", sources: ["docs"], web: "off" }), "Detailed · docs · web: off");
  assert.equal(settingsLabel({ depth: "short", sources: ["a", "b"], path: "x/", web: "always" }), "Short · this folder · web: on");
  assert.equal(settingsLabel({ depth: null, sources: [], web: "fallback" }), "Auto length · all sources · web: auto");
});

test("web is Off / Auto / On in the UI and keeps the four request values", () => {
  assert.deepEqual(WEB_CHOICES.map((c) => [c.value, c.label]), [["off", "Off"], ["fallback", "Auto (recommended)"], ["always", "On"]]);
  assert.match(WEB_CHOICES[1].hint, /cited nothing/);
  assert.equal(webRequest("default"), null);
  assert.deepEqual(["off", "fallback", "always", "agentic"].map(webRequest), ["off", "fallback", "always", "agentic"]);
});

test("an agentic value is shown as On with a note, never rewritten", () => {
  const choice = webChoice("agentic");
  assert.equal(choice.value, "always");
  assert.match(choice.note, /Admin/);
  assert.equal(webHint("agentic"), choice.note);
  assert.equal(webRequest("agentic"), "agentic");
  assert.equal(webChoice("fallback").note, null);
  assert.equal(settingsLabel({ depth: null, sources: [], web: "agentic" }), "Auto length · all sources · web: on while researching");
});

test("how it was answered, in one line", () => {
  assert.equal(
    howSummary(answer({ workflow: "agentic", receipt: { seconds: 6.24 }, steps: [{}, {}], research_plan: { web: { searches: 3 } } })),
    "agentic · 6.2 s · 2 steps · 3 web searches · gpt",
  );
});

test("one header line carries time, calls, passages, tokens and cost", () => {
  const receipt = { seconds: 6.24, model_calls: 3, input_tokens: 12000, cached_input_tokens: 4800, cached_share: 0.4, output_tokens: 300, reused: false, steps: [] };
  const cites = [cite(1, "a.md"), cite(2, "b.md")];
  assert.equal(receiptHeader(receipt, cites), "6.2 s · 3 model calls · 2 passages · 12,000 in (40% cached) / 300 out tokens");
  assert.equal(
    receiptHeader({ ...receipt, model_calls: 1, cached_share: null, cost: { usd: 0.01234, priced_calls: 1, unpriced_models: [] } }, []),
    "6.2 s · 1 model call · 12,000 in / 300 out tokens · $0.0123",
  );
  assert.equal(receiptHeader({ ...receipt, input_tokens: 0, output_tokens: 0 }, []), "6.2 s · 3 model calls");
});

const { duration } = await load("activity/timingFormat.ts");

test("stage durations read at their own scale", () => {
  assert.equal(duration(null), "—");
  assert.equal(duration(850.4), "850 ms");
  assert.equal(duration(4200), "4.2 s");
  assert.equal(duration(42_000), "42 s");
  assert.equal(duration(186_000), "3.1 min");
  assert.equal(duration(5_400_000), "1.5 h");
});

test("captured evidence is labelled by how it arrived", () => {
  const base = cite(1, "captures/x/a.md", true, "captures");
  assert.equal(captureLabel(base), null);
  assert.equal(captureLabel({ ...base, origin: "capture", highlight: { seq: 0, exact: "e", note: "", anchored: "exact" } }), "your highlight");
  assert.equal(captureLabel({ ...base, origin: "added" }), "you added this");
  assert.match(captureLabel({ ...base, origin: "trail", capture: { capture_id: "c", url: "u", note: "", captured_at: "2026-12-14T09:00:00Z" } }), /^you read this on /);
  assert.equal(captureLabel({ ...base, origin: "capture" }), "you saved this");
});
