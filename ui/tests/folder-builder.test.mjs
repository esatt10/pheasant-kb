import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const extension = (name) => readFileSync(new URL(`../../extensions/capture/ui/${name}`, import.meta.url), "utf8");

test("a folder's Open in Builder link names its knowledge base, source and folder", async () => {
  const { builderFolderLink } = await load("browser/builderLink.ts");
  const link = builderFolderLink("kb one", "captures", "trail/2026-12-20/s1");
  const url = new URL(link, "https://region.example");
  assert.equal(url.pathname, "/builder");
  assert.equal(url.searchParams.get("kb"), "kb one");
  assert.equal(url.searchParams.get("source"), "captures");
  assert.equal(url.searchParams.get("folder"), "trail/2026-12-20/s1");
});

test("a folder mark makes the folder private or shared through the visibility route", () => {
  const mark = read("browser/FolderMark.tsx");
  assert.match(mark, /request<unknown>\("\/documents\/private"/);
  assert.match(mark, /method: "PATCH"/);
  assert.match(mark, /folder: true/);
  assert.match(mark, /Make private/);
  assert.match(mark, /Make shared/);
  assert.doesNotMatch(mark, /<(button|input|select|textarea)[\s>]/);
});

test("the source browser offers the folder mark and Open in Builder for the folder it shows", () => {
  const browser = read("browser/SourceBrowser.tsx");
  assert.match(browser, /import \{ FolderMark \} from "\.\/FolderMark"/);
  assert.match(browser, /builderFolderLink\(getActiveKnowledgeBase\(\), browser\.source, first\.path\)/);
  assert.match(browser, /Open in Builder/);
});

test("a trail session opens the Builder with its own folder selected", () => {
  const trail = extension("TrailPage.tsx");
  assert.match(trail, /builderFolderLink\(knowledgeBase, "captures", session\.folder\)/);
});

test("the Builder seeds a folder selector from the link and adds the folder's documents through the selector", () => {
  const builder = read("pages/KnowledgeBuilder.tsx");
  assert.match(builder, /const source=params\.get\("source"\), folder=params\.get\("folder"\)/);
  assert.match(builder, /const seed=kb&&source&&folder\?\{kb,source,folder\}:null/);
  assert.match(builder, /change\(members, false, \{ type: "folder", kb: target\.kb, source: target\.source, folder: target\.folder \}\)/);
  assert.match(builder, /if \(!target \|\| !mutable\) return;/);
});
