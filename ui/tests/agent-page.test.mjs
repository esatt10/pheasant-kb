import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const { tabOf, sentPage, chipsOf, aboutSays, showsBase, touchedCss, BASE, MOST_BYTES, MOST_ITEMS } = await load("agent/pageModel.ts");
const now = (more = {}) => ({ tab: "sources", knowledgeBase: "q3", open: [], picked: [], left: new Set(), ...more });
const source = (id) => ({ kind: "source", id, name: `the ${id}` });

test("every tab but Ask and Agent gets the popup, extension tabs too", () => {
  assert.equal(tabOf("/"), null);
  assert.equal(tabOf("/agent"), null);
  assert.equal(tabOf("/sources"), "sources");
  assert.equal(tabOf("/evaluation"), "quality");
  assert.equal(tabOf("/ai-history/topics"), "ai-history");
  assert.equal(tabOf("/gtm"), "gtm");
  assert.equal(tabOf("/no such!"), null);
  const places = readFileSync(new URL("../src/shell/places.ts", import.meta.url), "utf8");
  const routes = [...places.matchAll(/ to: "(\/[^"]*)"/g)].map((found) => found[1]);
  assert.ok(routes.length > 12);
  for (const route of routes) assert.equal(tabOf(route) === null, ["/", "/agent"].includes(route), route);
});

test("the server describes each core tab the app can name", () => {
  const python = readFileSync(new URL("../../src/pheasant/services/page_tabs.py", import.meta.url), "utf8");
  const places = readFileSync(new URL("../src/shell/places.ts", import.meta.url), "utf8");
  for (const [, route] of places.matchAll(/ to: "(\/[^"]+)"/g)) {
    const tab = tabOf(route);
    if (tab) assert.match(python, new RegExp(`PageTab\\(\\s*"${tab}"`), tab);
  }
});

test("only kinds and ids are sent, never a name", () => {
  const page = sentPage(now({ open: [source("handbook")], picked: [source("a"), source("a"), source("b")] }));
  assert.deepEqual(page, {
    tab: "sources",
    knowledge_base: "q3",
    open: [{ kind: "source", id: "handbook" }],
    picked: [{ kind: "source", id: "a" }, { kind: "source", id: "b" }],
  });
  assert.ok(!JSON.stringify(page).includes("the "));
});

test("what is sent stays under the limits, picked things first", () => {
  const many = Array.from({ length: 60 }, (_, at) => source(`s${at}`));
  const page = sentPage(now({ open: many, picked: many.slice(0, 20) }));
  assert.equal(page.picked.length + page.open.length, MOST_ITEMS);
  assert.equal(page.picked.length, 20);
  const long = Array.from({ length: 25 }, (_, at) => source(`${at}`.padEnd(300, "x")));
  const kept = sentPage(now({ picked: long }));
  assert.ok(new TextEncoder().encode(JSON.stringify(kept)).length <= MOST_BYTES);
  assert.ok(kept.picked.length > 0);
});

test("a chip taken out is not sent, and without the knowledge base nothing in it is", () => {
  const held = { open: [source("a"), source("b")] };
  assert.deepEqual(sentPage(now({ ...held, left: new Set(["source/a"]) })).open, [{ kind: "source", id: "b" }]);
  assert.deepEqual(sentPage(now({ ...held, left: new Set([BASE]) })), { tab: "sources" });
  assert.deepEqual(sentPage(now(held), false), { tab: "sources", knowledge_base: "q3" });
  assert.equal(showsBase("workspace"), false);
  assert.equal(showsBase("sources"), true);
});

test("chips carry the server's names, and the words above a message say what it was about", () => {
  const page = sentPage(now({ open: [source("a")], picked: [source("b")] }));
  const looks = { tab: "sources", label: "Sources", offers: [], chips: [{ kind: "source", label: "Source", id: "a", name: "Handbook", says: "it is paused", picked: false }] };
  const chips = chipsOf(page, looks, [source("a"), source("b")], "Q3 launch");
  assert.deepEqual(chips.map((one) => one.name), ["Q3 launch", "Handbook", "the b"]);
  assert.equal(aboutSays("Sources", chips), "Sources: the b");
  assert.equal(aboutSays("Sources", chips.slice(0, 2)), "Sources: Handbook");
  assert.equal(aboutSays("Sources", chips.slice(0, 1)), "Sources");
  const four = Array.from({ length: 4 }, (_, at) => ({ key: `source/${at}`, name: String(at), says: "", picked: true }));
  assert.equal(aboutSays("Sources", four), "Sources: 4 picked");
});

test("a changed row is marked by its own id, whatever the id holds", () => {
  assert.equal(touchedCss(["source/a"]), '[data-item="source/a"]');
  assert.equal(touchedCss(['page/a"]{}</style>']), '[data-item="page/a\\"]{} /style>"]');
});

test("every page that lists something marks its rows and can tell what is open", () => {
  const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
  const pages = {
    "../src/pages/SourcesPage.tsx": "source",
    "../src/pages/WatchesPage.tsx": "watch",
    "../src/schedules/TaskRow.tsx": "task",
    "../src/artifacts/ArtifactsPanel.tsx": "report",
    "../src/findings/FindingsPanel.tsx": "finding",
    "../src/pages/GapsPage.tsx": "gap",
    "../src/pages/ActivityPage.tsx": "job",
    "../src/admin/SettingsList.tsx": "setting",
    "../src/pages/WorkspacePage.tsx": "knowledge_base",
    "../src/wiki/WikiPage.tsx": "wiki_page",
    "../../extensions/gtm/ui/CompanyList.tsx": "company",
    "../../extensions/capture/ui/CapturesPage.tsx": "capture",
    "../../extensions/workplace/ui/WorkplacePage.tsx": "channel",
  };
  const kinds = [
    "../../src/pheasant/services/page_tabs.py",
    ...readdirSync(new URL("../../extensions", import.meta.url)).filter((name) => name !== "always-on").map((name) => `../../extensions/${name}/src/pheasant_${name}/page.py`),
  ].map(read).join("\n");
  for (const [path, kind] of Object.entries(pages)) {
    assert.match(read(path), new RegExp(`itemMark\\("${kind}"`), path);
    assert.match(kinds, new RegExp(`PageKind\\(\\s*"${kind}"`), kind);
  }
  for (const [path, kind] of [["../src/pages/GraphPage.tsx", "node"], ["../src/pages/EvaluationPage.tsx", "measurement"], ["../src/pages/TuningPage.tsx", "tuning_run"], ["../src/builder/Builder.tsx", "knowledge_base"], ["../../extensions/gtm/ui/GtmCatalog.tsx", "company"]]) {
    assert.match(read(path), new RegExp(`useOpenItem\\("${kind}"`), path);
  }
});
