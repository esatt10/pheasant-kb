import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("the artifacts client sends a trimmed q only when it has text", () => {
  const client = read("api/client.ts");
  assert.match(client, /q\?: string/);
  assert.match(client, /if \(params\.q\?\.trim\(\)\) query\.set\("q", params\.q\.trim\(\)\)/);
});

test("the artifact list searches debounced and caches per query", () => {
  const panel = read("artifacts/ArtifactsPanel.tsx");
  assert.match(panel, /SEARCH_DEBOUNCE_MS = 250/);
  assert.match(panel, /queryKey: \["artifacts", archived, query\]/);
  assert.match(panel, /api\.artifacts\(\{ archived, q: query \|\| undefined \}\)/);
  assert.match(panel, /setTimeout\(\(\) => setQuery\(search\.trim\(\)\), SEARCH_DEBOUNCE_MS\)/);
});

test("the search box explains wildcards and names the query when nothing matches", () => {
  const panel = read("artifacts/ArtifactsPanel.tsx");
  assert.match(panel, /Use \* for any run of characters and \? for one character/);
  assert.match(panel, /match “\{query\}”/);
  assert.match(panel, /serviceErrorMessage\(list\.error\)/);
});

test("the knowledge records editor is gone from the artifacts page", () => {
  assert.doesNotMatch(read("pages/ArtifactsPage.tsx"), /ArtifactRecords/);
  assert.equal(existsSync(new URL("../src/artifacts/ArtifactRecords.tsx", import.meta.url)), false);
  assert.equal(existsSync(new URL("../src/artifacts/CandidateReview.tsx", import.meta.url)), false);
  assert.doesNotMatch(read("api/client.ts"), /\/artifacts\/records|\/artifacts\/candidates/);
});

test("the artifact list shows the wiki's pages and opens them", () => {
  const panel = read("artifacts/ArtifactsPanel.tsx");
  const group = read("artifacts/WikiGroup.tsx");
  assert.match(panel, /archived \? undefined : list\.data\?\.wiki/);
  assert.match(panel, /<WikiGroup /);
  assert.match(group, /\/wiki\?page=\$\{encodeURIComponent\(page\.slug\)\}/);
  assert.match(group, /to="\/wiki"/);
});
