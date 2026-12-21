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
