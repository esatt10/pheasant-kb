import assert from "node:assert/strict";
import test from "node:test";
import { createSpool, SpoolFull } from "../src/spool.mjs";
import { createStore } from "../src/store.mjs";

function memoryArea() {
  const data = {};
  return {
    async get(keys) {
      return Object.fromEntries(keys.filter((key) => key in data).map((key) => [key, structuredClone(data[key])]));
    },
    async set(items) {
      for (const [key, value] of Object.entries(items)) data[key] = structuredClone(value);
    },
  };
}

function spoolWith(options = {}) {
  return createSpool(createStore(memoryArea()), { digest: async (text) => `k${text.length}:${text}`, ...options });
}

const page = (note) => ({ url: "https://example.com/a", title: "A", html: "<p>x</p>", note, highlights: [] });

test("the same capture queued twice is one item", async () => {
  const spool = spoolWith();
  const first = await spool.add(page("n"));
  const second = await spool.add(page("n"));
  assert.equal(first.queued, true);
  assert.equal(second.queued, false);
  assert.equal(first.key, second.key);
  assert.equal((await spool.list()).length, 1);
});

test("a replay sends each item once and clears what the region took", async () => {
  const spool = spoolWith();
  await spool.add(page("one"));
  await spool.add(page("two"));
  const sent = [];
  const summary = await spool.replay(async (payload) => {
    sent.push(payload.note);
    return "sent";
  });
  assert.deepEqual(summary, { sent: 2, refused: 0, kept: 0 });
  assert.deepEqual(sent, ["one", "two"]);
  assert.equal((await spool.list()).length, 0);
});

test("a lost acknowledgement sends again, and the region keeps one capture", async () => {
  const region = new Map();
  const spool = spoolWith();
  await spool.add(page("offline"));
  let answered = false;
  const send = async (payload, key) => {
    region.set(key, payload);
    if (!answered) {
      answered = true;
      throw new Error("connection reset after the region stored it");
    }
    return "sent";
  };
  assert.deepEqual(await spool.replay(send), { sent: 0, refused: 0, kept: 1 });
  assert.deepEqual(await spool.replay(send), { sent: 1, refused: 0, kept: 0 });
  assert.equal(region.size, 1);
  assert.equal((await spool.list()).length, 0);
});

test("concurrent replays never send an item twice", async () => {
  const spool = spoolWith();
  await spool.add(page("slow"));
  let calls = 0;
  const send = async () => {
    calls += 1;
    await new Promise((resolve) => setTimeout(resolve, 20));
    return "sent";
  };
  const [a, b] = await Promise.all([spool.replay(send), spool.replay(send)]);
  assert.equal(calls, 1);
  assert.equal(a.sent + b.sent, 1);
});

test("refused items leave the queue and retryable ones stay with an attempt count", async () => {
  const spool = spoolWith();
  await spool.add(page("bad"));
  await spool.add(page("later"));
  const summary = await spool.replay(async (payload) => (payload.note === "bad" ? "refused" : "retry"));
  assert.deepEqual(summary, { sent: 0, refused: 1, kept: 1 });
  const [kept] = await spool.list();
  assert.equal(kept.payload.note, "later");
  assert.equal(kept.attempts, 1);
});

test("a full queue refuses the new capture and keeps what it has", async () => {
  const spool = spoolWith({ limit: 2 });
  await spool.add(page("a"));
  await spool.add(page("b"));
  await assert.rejects(spool.add(page("c")), SpoolFull);
  assert.equal((await spool.list()).length, 2);
});
