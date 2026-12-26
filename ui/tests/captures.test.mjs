import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { load } from "./load.mjs";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const EXTENSION = join(ROOT, "extensions", "capture", "ui");

async function model() {
  const source = readFileSync(join(EXTENSION, "model.ts"), "utf8");
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2021 } }).outputText;
  return import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
}

const read = (name) => readFileSync(join(EXTENSION, name), "utf8");

test("the captures query asks for added pages only when the filter says so", async () => {
  const { capturesQuery, queryString } = await model();
  assert.equal(capturesQuery("all"), "?limit=50");
  assert.equal(capturesQuery("added"), "?origin=added&limit=50");
  assert.equal(capturesQuery("added", 10), "?origin=added&limit=10");
  assert.equal(queryString({ a: null, b: undefined, c: "", d: false, e: 0 }), "?e=0");
});

test("a captured URL becomes a link only when it is http or https", async () => {
  const { safeHref, hostOf } = await model();
  assert.equal(safeHref("javascript:alert(1)"), undefined);
  assert.equal(safeHref("data:text/html,x"), undefined);
  assert.equal(safeHref("https://example.test/a"), "https://example.test/a");
  assert.equal(safeHref("HTTP://example.test/a"), "HTTP://example.test/a");
  assert.equal(hostOf("https://example.test/a?b=c"), "example.test");
});

test("a mark offers the other state in one click", async () => {
  const { markChange, privacyLabel } = await model();
  assert.deepEqual(markChange(true), { private: false, label: "Make shared" });
  assert.deepEqual(markChange(false), { private: true, label: "Make private" });
  assert.equal(privacyLabel(true), "Private, only you");
  assert.equal(privacyLabel(false), "Shared with the region");
});

test("origins read as the person sees them", async () => {
  const { originLabel } = await model();
  assert.equal(originLabel("added"), "You added this");
  assert.equal(originLabel("capture"), "You saved this");
  assert.equal(originLabel("trail"), "From your trail");
  assert.equal(originLabel("agent"), "An agent read this");
});

test("the captures page opens the viewer with its highlights and asks with the capture attached", () => {
  const page = read("CapturesPage.tsx");
  assert.match(page, /type: "open-file"/);
  assert.match(page, /highlights: detail\.highlight_items\.map\(\(item\) => item\.exact\)/);
  assert.match(page, /\/\?capture=\$\{encodeURIComponent\(capture\.capture_id\)\}/);
  assert.match(page, /navigate\("\/"\)/);
});

test("the knowledge base mark switches between owner-only and everyone in one click", () => {
  const page = read("CapturesPage.tsx");
  assert.match(page, /knowledgeBases\.update\(activeId, \{ visibility: isPrivate \? "owner" : "everyone" \}\)/);
  assert.match(page, /isPrivate=\{entry\.visibility === "owner"\}/);
});

test("Ask reads ?capture= once, scopes the composer to that capture and removes the parameter", () => {
  const hook = read("../../../ui/src/chat/captureAttach.ts");
  assert.match(hook, /params\.get\("capture"\)/);
  assert.match(hook, /next\.delete\("capture"\)/);
  assert.match(hook, /type: "set-path-scope", scope: \{ source: row\.source, path: row\.path, kind: "file" \}/);
  assert.match(read("../../../ui/src/chat/ChatPanel.tsx"), /useCaptureAttach\(\);/);
});

test("trail citations and capture citations are labelled in the answer", async () => {
  const { captureLabel } = await load("chat/trustModel.ts");
  assert.equal(captureLabel({ origin: "added", highlight: undefined }), "you added this");
  assert.equal(captureLabel({ origin: "capture", highlight: { seq: 1, exact: "x", note: "", anchored: "exact" } }), "your highlight");
  assert.equal(captureLabel({ origin: "capture" }), "you saved this");
  assert.equal(captureLabel({ origin: "agent" }), "an agent read this");
  assert.match(captureLabel({ origin: "trail", capture: { capture_id: "c", url: "u", note: "", captured_at: "2026-12-21T10:00:00Z" } }), /^you read this on /);
  assert.equal(captureLabel({ origin: "live" }), null);
  const strip = readFileSync(join(ROOT, "ui", "src", "chat", "SourceStrip.tsx"), "utf8");
  assert.match(strip, /captureLabel\(citation\)/);
});

test("every capture origin the server writes has an activity kind the Activity page can label", () => {
  const root = fileURLToPath(new URL("../..", import.meta.url));
  const service = readFileSync(join(root, "extensions", "capture", "src", "pheasant_capture", "service.py"), "utf8");
  const folders = service.match(/^FOLDERS = \{([^}]*)\}/m);
  assert.ok(folders, "service.py declares FOLDERS");
  const origins = [...folders[1].matchAll(/"(\w+)":/g)].map((match) => match[1]).sort();
  const extension = readFileSync(join(root, "extensions", "capture", "ui", "extension.tsx"), "utf8");
  const block = extension.match(/activityKinds: \{([\s\S]*?)\n  \},/);
  assert.ok(block, "extension.tsx registers activityKinds");
  const kinds = Object.fromEntries([...block[1].matchAll(/(\w+): \{ label: "([^"]+)" \}/g)].map((m) => [m[1], m[2]]));
  assert.deepEqual(Object.keys(kinds).filter((kind) => kind !== "browser_job").sort(), origins);
  assert.equal(kinds.browser_job, "Unread pages");
  for (const origin of origins) assert.ok(kinds[origin].trim().length > 0, `${origin} has a label`);
  const types = readFileSync(join(root, "extensions", "capture", "ui", "types.ts"), "utf8");
  const union = types.match(/export type CaptureOrigin = ([^;]+);/)[1];
  assert.deepEqual([...union.matchAll(/"(\w+)"/g)].map((m) => m[1]).sort(), origins);
  const activity = readFileSync(join(root, "ui", "src", "pages", "ActivityPage.tsx"), "utf8");
  assert.match(activity, /activityKinds\?\.\[item\.kind\.split\(":"\)\[1\] \?\? ""\]\?\.label/);
});

test("a kept capture lists the trail sessions it was seen in, by topic and day", async () => {
  const { seenIn } = await model();
  const session = (id, topic, captureId) => ({
    session_id: id,
    folder: `trail/${id}`,
    started_at: "2026-12-20T09:00:00Z",
    ended_at: "2026-12-20T09:30:00Z",
    topic,
    events: [{ capture_id: captureId }],
    uploads: [],
  });
  const sessions = [
    session("a", ["pricing", "tiers", "trial", "limits"], "cap-1"),
    session("b", [], "cap-2"),
    { ...session("c", ["other"], null), events: [{ capture_id: null }] },
  ];
  assert.match(seenIn(sessions, "cap-1")[0], /^pricing, tiers, trial · /);
  assert.equal(seenIn(sessions, "cap-2")[0].startsWith("Untitled session · "), true);
  assert.deepEqual(seenIn(sessions, "cap-9"), []);
  const page = read("CapturesPage.tsx");
  assert.match(page, /Seen in /);
  assert.match(page, /queryKey: \["trail-sessions"\]/);
});

test("captures, trail and agent research are one place with AI history, and the old URLs choose the tab", async () => {
  const { hubTab, HUB_TABS } = await model();
  assert.deepEqual(HUB_TABS.map((tab) => tab.to), ["/captures", "/trail", "/agent-research", "/ai-history"]);
  assert.equal(hubTab("/ai-history/channels", null), "history");
  assert.equal(hubTab("/captures", null), "captures");
  assert.equal(hubTab("/trail", null), "trail");
  assert.equal(hubTab("/agent-research", null), "agents");
  assert.equal(hubTab("/trail", "cap-1"), "captures");
  const extension = read("extension.tsx");
  assert.match(extension, /landing: "\/captures"/);
  assert.equal([...extension.matchAll(/Page: CaptureHub/g)].length, 8);
  const { navigation } = await load("shell/places.ts");
  const nav = { section: "Workspace", order: 30, icon: "capture", landing: "/captures", label: "Captures and research" };
  const routes = HUB_TABS.map((tab) => ({ path: tab.to, label: tab.label }));
  const mine = navigation([{ id: "capture", routes, nav }], () => true).more.filter((place) => place.id.startsWith("capture"));
  assert.equal(mine.length, 1);
  assert.deepEqual(mine[0].matches, ["/trail", "/agent-research", "/ai-history"]);
});

test("the guide opens until something is used, then stays as the person left it", async () => {
  const { guideOpen, stepOpen, stepBadge } = await model();
  assert.equal(guideOpen({ used: false }, null), true);
  assert.equal(guideOpen({ used: true }, null), false);
  assert.equal(guideOpen({ used: true }, "open"), true);
  assert.equal(guideOpen({ used: false }, "closed"), false);
  const steps = [
    { id: "extension", area: "captures", done: false, available: false },
    { id: "first_capture", area: "captures", done: false, available: true },
    { id: "agent", area: "agents", done: true, available: true },
  ];
  assert.deepEqual(steps.map((step) => stepOpen(step, "captures", steps)), [false, true, false]);
  assert.deepEqual(steps.map((step) => stepOpen(step, "agents", steps)), [false, false, false]);
  assert.deepEqual(steps.map(stepBadge), ["Off here", "To do", "Done"]);
});

test("pages a site refused are attention, not running work, on the Activity page and its badge", async () => {
  const { badge, caption, stateLabel } = await load("activity/model.ts");
  const item = {
    id: "capture:pages:web", kind: "capture:browser_job", state: "attention", active: false, outcome: null, lapsed: false,
    retry: false, started_at: "2026-12-21T00:00:00Z", finished_at: null, progress: { detail: "Not running. 29 refused." },
  };
  assert.deepEqual(badge([item]), { count: 0, tone: "none" });
  assert.equal(stateLabel(item), "needs attention");
  assert.equal(caption(item), "Not running. 29 refused.");
  const page = readFileSync(join(ROOT, "ui", "src", "pages", "ActivityPage.tsx"), "utf8");
  assert.match(page, /aria-label="Needs attention"/);
  assert.match(page, /item\.state === "attention" \|\|/);
  assert.match(read("extension.tsx"), /registerActivityDetail\("capture:browser_job", UnreadPagesDetail\)/);
  assert.match(read("UnreadPagesDetail.tsx"), /clearExtensionActivity\(`\$\{item\.id\}\|\$\{site\}`\)/);
});
