import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("Sources shows Needs your browser with the job's page count", () => {
  const page = read("pages/SourcesPage.tsx");
  const status = read("components/SourceStatus.tsx");
  assert.match(page, /queryFn: api\.browserJobs/);
  assert.match(page, /<NeedsBrowser jobs=\{\(browserJobs\.data \?\? \[\]\)\.filter\(\(job\) => job\.source === source\.name\)\}/);
  assert.match(status, /Needs your browser · \{pages\}/);
});

test("source health shows who read the rescued pages and when", () => {
  const status = read("components/SourceStatus.tsx");
  const types = read("api/types.ts");
  assert.match(status, /health\.rescue\.text/);
  assert.match(types, /rescue\?: SourceRescue \| null/);
});

test("a region without the capture extension lists no jobs instead of failing", () => {
  const client = read("api/client.ts");
  assert.match(client, /request<\{ jobs: BrowserJob\[\] \}>\("\/me\/browser-jobs"\)[\s\S]{0,120}\(\) => \[\] as BrowserJob\[\]/);
});
