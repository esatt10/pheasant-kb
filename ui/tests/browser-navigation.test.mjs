import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";
const code = ts.transpileModule(readFileSync(new URL("../src/state/browserNavigation.ts", import.meta.url), "utf8"), { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { browseFile, browseFolder } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const reading = {
  open: true,
  source: "artifacts",
  path: "2026/12/01/shared/first--1",
  file: { source: "artifacts", path: "2026/12/01/shared/first--1/README.md", chunkId: "c1" },
  reveal: 3,
};

test("a link to a folder shows the folder, not the file left open in that source", () => {
  const next = browseFolder(reading, "artifacts", "2026/12/01/shared/second--2", "link");
  assert.equal(next.path, "2026/12/01/shared/second--2");
  assert.equal(next.file, null);
  assert.equal(next.open, true);
});

test("walking within the view keeps the open file beside the list", () => {
  const next = browseFolder(reading, "artifacts", "2026/12/01", "within");
  assert.deepEqual(next.file, reading.file);
  assert.equal(next.reveal, 3);
});

test("walking into another source closes a file it cannot show beside the list", () => {
  assert.equal(browseFolder(reading, "docs", "", "within").file, null);
});

test("every link moves reveal, even to the place already open", () => {
  const again = browseFolder(reading, reading.source, reading.path, "link");
  assert.equal(again.reveal, 4);
  assert.equal(browseFolder(again, reading.source, reading.path, "link").reveal, 5);
  assert.equal(browseFolder({ open: false, source: null, path: "", file: null }, null, "", "link").reveal, 1);
});

test("a link to a file replaces the open one and lists its folder", () => {
  const file = { source: "docs", path: "guide/setup.md", chunkId: "c9" };
  const next = browseFile(reading, file, "link");
  assert.deepEqual(next.file, file);
  assert.equal(next.source, "docs");
  assert.equal(next.path, "guide");
  assert.equal(next.reveal, 4);
  assert.equal(browseFile(reading, { source: "docs", path: "top.md" }, "link").path, "");
});

test("a link inside the open document moves the view without counting as a link", () => {
  const next = browseFile(reading, { source: "artifacts", path: "2026/12/01/shared/first--1/notes.md" }, "within");
  assert.equal(next.reveal, 3);
  assert.equal(next.file.path, "2026/12/01/shared/first--1/notes.md");
});
