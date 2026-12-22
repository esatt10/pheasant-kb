import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { manifestFor } from "../src/manifest.mjs";
import {
  badgeForJobs,
  exportArchive,
  fetchPage,
  MAX_IN_FLIGHT,
  originPattern,
  prompt,
  jobsSummary,
  readJob,
  releaseSiteAccess,
  requestSiteAccess,
  rescueText,
  runJob,
  tabQueue,
} from "../src/rescue.mjs";

const SITE = "https://intranet.example";
const PAGE = "<html><body><article>" + "Quarterly plan text. ".repeat(30) + "</article></body></html>";
const SHELL = "<html><body><div id='root'></div><script src='a.js'></script></body></html>";

function fakeFetch(seen, { redirect } = {}) {
  let inFlight = 0;
  return async (url, options) => {
    seen.push({ url, method: options.method });
    inFlight += 1;
    seen.peak = Math.max(seen.peak ?? 0, inFlight);
    await new Promise((resolve) => setTimeout(resolve, 5));
    inFlight -= 1;
    const body = url.includes("/app/") ? SHELL : PAGE;
    return { ok: true, status: 200, url: redirect ?? url, text: async () => body };
  };
}

test("site access is one origin, asked on the click and removed at the end", async () => {
  const calls = [];
  const permissions = {
    request: async (asked) => {
      calls.push(["request", asked]);
      return true;
    },
    remove: async (asked) => {
      calls.push(["remove", asked]);
      return true;
    },
  };
  const job = { job_id: "bj-1", site: SITE };
  const urls = [`${SITE}/a`, `${SITE}/b`];
  const posted = [];
  const call = async ({ method, path, body }) => {
    posted.push({ method, path, body });
    if (path.endsWith("/token")) return { ok: true, data: { token: "t", site: SITE, urls } };
    return { ok: true, data: { status: "done" } };
  };
  const result = await runJob({ call, permissions, job, fetchImpl: fakeFetch([]) });
  assert.equal(result.outcome, "sent");
  assert.deepEqual(calls, [
    ["request", { origins: [`${SITE}/*`] }],
    ["remove", { origins: [`${SITE}/*`] }],
  ]);
  assert.equal(posted.filter((p) => p.path.endsWith("/items")).length, 1);
  assert.equal(posted[1].body.token, "t");
  assert.equal(originPattern(`${SITE}/x/y?z`), `${SITE}/*`);
});

test("a declined permission sends nothing", async () => {
  const permissions = { request: async () => false, remove: async () => true };
  const call = async () => assert.fail("no request without site access");
  const result = await runJob({ call, permissions, job: { job_id: "j", site: SITE } });
  assert.equal(result.outcome, "declined");
});

test("fetches are GET, on the job's host, and a cross-host redirect is refused", async () => {
  const seen = [];
  await fetchPage(`${SITE}/a`, SITE, fakeFetch(seen));
  assert.deepEqual(seen.map((s) => s.method), ["GET"]);
  await assert.rejects(fetchPage("https://other.example/a", SITE, fakeFetch([])), /not a page/);
  await assert.rejects(
    fetchPage(`${SITE}/a`, SITE, fakeFetch([], { redirect: "https://login.other.example/" })),
    /redirected off/,
  );
});

test("at most four pages in flight and one background tab", async () => {
  const seen = [];
  const urls = [...Array.from({ length: 12 }, (_, i) => `${SITE}/p/${i}`), `${SITE}/app/1`, `${SITE}/app/2`];
  let open = 0;
  let peakTabs = 0;
  const render = async () => {
    open += 1;
    peakTabs = Math.max(peakTabs, open);
    await new Promise((resolve) => setTimeout(resolve, 10));
    open -= 1;
    return PAGE;
  };
  const read = await readJob({ ticket: { site: SITE, urls }, fetchImpl: fakeFetch(seen), render });
  assert.equal(read.items.length, urls.length);
  assert.ok(read.peak <= MAX_IN_FLIGHT && seen.peak <= MAX_IN_FLIGHT);
  assert.equal(peakTabs, 1);
  const queue = tabQueue(render);
  await Promise.all([queue.render("a"), queue.render("b")]);
  assert.equal(queue.open, 0);
});

test("the prompt names the site, pages, knowledge base and readers", () => {
  const shown = prompt({
    site: SITE,
    pages: 36,
    knowledge_base: "team",
    readers: "everyone",
    private_until_checked: true,
    every_sync: false,
  });
  assert.match(shown.title, /36 pages of intranet\.example/);
  assert.match(shown.body, /team/);
  assert.match(shown.body, /private to you until you check/);
  assert.deepEqual(shown.actions.map((a) => a.label), ["Read with my browser", "Export a file instead"]);
  assert.equal(badgeForJobs([{ status: "open" }, { status: "done" }]), "1");
});

test("the export fallback is one ZIP of Markdown, snapshots and a manifest", () => {
  const zip = exportArchive([
    { url: `${SITE}/a`, markdown: "# A", snapshot: new Uint8Array([1, 2, 3]) },
    { url: `${SITE}/b`, markdown: "# B" },
  ]);
  const text = Buffer.from(zip).toString("latin1");
  assert.ok(text.startsWith("PK\u0003\u0004"));
  for (const name of ["pages/0.md", "pages/1.md", "snapshots/0.mhtml", "manifest.json"]) {
    assert.ok(text.includes(name), name);
  }
  assert.ok(text.includes(`"url":"${SITE}/b"`));
});

test("the manifest asks for no cookies and only optional site access", () => {
  for (const browser of ["chromium", "firefox"]) {
    const manifest = manifestFor(browser);
    assert.ok(!manifest.permissions.includes("cookies"));
    assert.deepEqual(manifest.host_permissions, []);
  }
  assert.deepEqual(manifestFor("chromium").optional_permissions, ["pageCapture"]);
});

test("access already granted from the page is not asked for again without a click", async () => {
  const asked = [];
  const permissions = {
    contains: async () => true,
    request: async (wanted) => {
      asked.push(wanted);
      throw new Error("This function must be called during a user gesture");
    },
    remove: async () => {
      throw new Error("You cannot remove required permissions");
    },
  };
  assert.equal(await requestSiteAccess(permissions, "https://a.example"), true);
  assert.deepEqual(asked, []);
  assert.equal(await releaseSiteAccess(permissions, "https://a.example"), false);
});

test("waiting pages are summed over sites and the outcome says what was read", () => {
  const summary = jobsSummary([
    { status: "open", pages: 5, site: "https://a.example" },
    { status: "open", pages: 1, site: "https://b.example" },
    { status: "done", pages: 9, site: "https://c.example" },
  ]);
  assert.equal(summary.open.length, 2);
  assert.equal(summary.text, "6 pages on 2 sites could not be read by your region");
  assert.equal(
    rescueText([{ outcome: "sent", result: { stored: [1, 2] }, failed: [{}] }, { outcome: "nothing", failed: [] }]),
    "Read 2 pages. 1 did not open in your browser either. 1 site sent nothing.",
  );
});

test("the popup offers the waiting pages and asks for access from the click itself", () => {
  const popup = readFileSync(new URL("../src/popup.mjs", import.meta.url), "utf8");
  assert.match(popup, /popup\.html\?jobs=1/);
  assert.match(popup, /api\.permissions\.request\([\s\S]{0,120}originPattern\(job\.site\)/);
  assert.match(popup, /type: "rescueAll"/);
});
