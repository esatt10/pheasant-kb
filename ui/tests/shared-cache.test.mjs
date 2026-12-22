import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { after } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { build } from "esbuild";

const folder = mkdtempSync(join(tmpdir(), "pheasant-cache-"));
after(() => rmSync(folder, { recursive: true, force: true }));
const outfile = join(folder, "cache.mjs");
await build({
  stdin: {
    contents: `export * from "./src/api/cache"; export { ambientSignal } from "./src/api/ambientSignal"; export { QueryObserver } from "@tanstack/react-query";`,
    resolveDir: fileURLToPath(new URL("..", import.meta.url)),
    loader: "ts",
  },
  bundle: true,
  format: "esm",
  platform: "node",
  outfile,
  logLevel: "silent",
});
const { ambientSignal, bindCacheScope, createSharedCache, finishesUnwatched, QueryObserver } =
  await import(pathToFileURL(outfile));

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

function deferred() {
  const calls = [];
  const queryFn = () => {
    const signal = ambientSignal();
    return new Promise((resolve, reject) => {
      signal?.addEventListener("abort", () => reject(new Error("aborted")));
      calls.push({ signal, resolve });
    });
  };
  return { calls, queryFn };
}

function events() {
  const listeners = new Set();
  const on = (listener) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  };
  return { on, fire: () => listeners.forEach((listener) => listener()) };
}

function scoped(client) {
  const kb = events();
  const person = events();
  const signedOut = events();
  let current = "";
  const stop = bindCacheScope(client, {
    knowledgeBase: () => current,
    onKnowledgeBase: kb.on,
    onPerson: person.on,
    onSignedOut: signedOut.on,
  });
  return { stop, person, signedOut, open: (id) => { current = id; kb.fire(); } };
}

test("two components asking at once make one request", async () => {
  const client = createSharedCache();
  const { calls, queryFn } = deferred();
  const stops = [1, 2].map(() => new QueryObserver(client, { queryKey: ["sources"], queryFn }).subscribe(() => {}));
  await settle();
  assert.equal(calls.length, 1);
  calls[0].resolve(["docs"]);
  await settle();
  stops.forEach((stop) => stop());
  client.clear();
});

test("returning to a page shows its last data at once and refreshes behind it", async () => {
  const client = createSharedCache();
  let served = 0;
  const options = { queryKey: ["gaps", "open"], queryFn: async () => ++served, staleTime: 0 };
  const first = new QueryObserver(client, options);
  first.subscribe(() => {})();
  const stop = first.subscribe(() => {});
  await settle();
  stop();
  const again = new QueryObserver(client, options);
  assert.equal(again.getCurrentResult().data, served);
  const before = served;
  const leave = again.subscribe(() => {});
  assert.equal(again.getCurrentResult().isFetching, true);
  await settle();
  assert.equal(again.getCurrentResult().data, before + 1);
  leave();
  client.clear();
});

test("leaving a page aborts its request; a page's first list is let finish", async () => {
  const client = createSharedCache();
  const diagnostics = deferred();
  const sources = deferred();
  const leave = [
    new QueryObserver(client, { queryKey: ["graph-diagnostics"], queryFn: diagnostics.queryFn, retry: false }),
    new QueryObserver(client, { queryKey: ["sources"], queryFn: sources.queryFn }),
  ].map((observer) => observer.subscribe(() => {}));
  await settle();
  leave.forEach((stop) => stop());
  await settle();
  assert.equal(diagnostics.calls[0].signal.aborted, true);
  assert.equal(client.getQueryState(["graph-diagnostics"]).fetchStatus, "idle");
  assert.equal(sources.calls[0].signal, undefined);
  sources.calls[0].resolve(["docs"]);
  await settle();
  assert.deepEqual(client.getQueryData(["sources"]), ["docs"]);
  assert.equal(finishesUnwatched(["sources"], true), false);
  client.clear();
});

test("another knowledge base never sees the last one's data", async () => {
  const client = createSharedCache();
  const scope = scoped(client);
  client.setQueryData(["gaps", "open"], "from A");
  client.setQueryData(["sources"], "from A");
  let answer = "from A";
  const observer = new QueryObserver(client, { queryKey: ["sources"], queryFn: async () => answer });
  const stop = observer.subscribe(() => {});
  scope.open("");
  assert.equal(client.getQueryData(["gaps", "open"]), "from A");
  answer = "from B";
  scope.open("b");
  assert.equal(client.getQueryData(["gaps", "open"]), undefined);
  assert.equal(observer.getCurrentResult().data, undefined);
  await settle();
  assert.equal(observer.getCurrentResult().data, "from B");
  stop();
  scope.stop();
  client.clear();
});

test("an answer for the last knowledge base that lands late is dropped", async () => {
  const client = createSharedCache();
  const scope = scoped(client);
  const { calls, queryFn } = deferred();
  const observer = new QueryObserver(client, { queryKey: ["sources"], queryFn });
  const stop = observer.subscribe(() => {});
  await settle();
  scope.open("b");
  await settle();
  assert.equal(calls.length, 2);
  calls[0].resolve("from A");
  await settle();
  assert.equal(observer.getCurrentResult().data, undefined);
  calls[1].resolve("from B");
  await settle();
  assert.equal(observer.getCurrentResult().data, "from B");
  stop();
  scope.stop();
  client.clear();
});

test("signing in or out as someone else, or an expired session, empties the cache", async () => {
  const client = createSharedCache();
  const scope = scoped(client);
  for (const change of [scope.person.fire, scope.signedOut.fire]) {
    client.setQueryData(["overview"], "private to ada");
    change();
    assert.equal(client.getQueryData(["overview"]), undefined);
  }
  scope.stop();
  client.clear();
});
