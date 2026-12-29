import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";
import { forget, markOf, needsAsking, personalKeys, personOf, PERSON_KEY, settlePerson, tagOf } from "../src/api/person.ts";

const GMAIL = personOf({ principal: "a@gmail.com", subject: "1", tenant_id: "https://accounts.google.com" });
const OUTLOOK = personOf({ principal: "a@outlook.com", subject: "2", tenant_id: "9188" });

function shelf(held = {}) {
  const map = new Map(Object.entries(held));
  return {
    get length() {
      return map.size;
    },
    key: (at) => [...map.keys()][at] ?? null,
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => void map.set(key, value),
    removeItem: (key) => void map.delete(key),
  };
}

const saved = (person, token) =>
  shelf({ "pheasant.agent.v1": "secret words", "pheasant.theme": "dark", "pheasant.api.token": token, [PERSON_KEY]: JSON.stringify({ person, mark: markOf(token) }) });

test("another person's sign-in wipes what the last one left, and keeps the device's choices", () => {
  const held = saved(GMAIL, "one");
  assert.equal(needsAsking([held], "two"), true);
  assert.equal(settlePerson([held], "two", { is: "known", person: OUTLOOK }), true);
  assert.deepEqual(personalKeys(held), []);
  assert.equal(held.getItem("pheasant.theme"), "dark");
  assert.equal(held.getItem("pheasant.api.token"), "one");
  assert.equal(tagOf(held).person, OUTLOOK);
});

test("the same person signing in again keeps their conversation", () => {
  const held = saved(GMAIL, "one");
  assert.equal(needsAsking([held], "one"), false);
  assert.equal(needsAsking([held], "two"), true);
  assert.equal(settlePerson([held], "two", { is: "known", person: GMAIL }), false);
  assert.equal(held.getItem("pheasant.agent.v1"), "secret words");
  assert.equal(needsAsking([held], "two"), false);
});

test("words with no owner, or a new sign-in nobody can confirm, are wiped", () => {
  const unowned = shelf({ "pheasant.agent.v1": "secret words" });
  assert.equal(settlePerson([unowned], "one", { is: "known", person: GMAIL }), true);
  for (const is of ["refused", "unreachable"]) {
    const held = saved(GMAIL, "one");
    assert.equal(settlePerson([held], "two", { is }), true, is);
    assert.equal(held.getItem("pheasant.agent.v1"), null);
  }
});

test("a chosen knowledge base with no owner stays, and one known to be another person's goes", () => {
  const held = shelf({ "pheasant.agent.v1": "secret words", "pheasant.knowledge-base": "launch" });
  settlePerson([held], "one", { is: "known", person: GMAIL });
  assert.deepEqual(personalKeys(held), ["pheasant.knowledge-base"]);
  settlePerson([held], "two", { is: "known", person: OUTLOOK });
  assert.deepEqual(personalKeys(held), []);
});

test("a server that is waking does not cost the same person their conversation", () => {
  const held = saved("nobody", "");
  assert.equal(needsAsking([held], ""), true);
  assert.equal(settlePerson([held], "", { is: "unreachable" }), false);
  assert.equal(held.getItem("pheasant.agent.v1"), "secret words");
});

test("the same address at two providers is two people", () => {
  const google = personOf({ principal: "a@x.com", subject: "1", tenant_id: "google" });
  assert.notEqual(google, personOf({ principal: "a@x.com", subject: "1", tenant_id: "microsoft" }));
});

test("a key nobody listed as the device's is wiped too", () => {
  const held = shelf({ "pheasant.something-new": "x", "other.app": "y" });
  forget([held]);
  assert.equal(held.getItem("pheasant.something-new"), null);
  assert.equal(held.getItem("other.app"), "y");
});

test("every key the app saves starts with pheasant, so none escapes", () => {
  const from = new URL("../src/", import.meta.url);
  const files = readdirSync(from, { recursive: true }).filter((name) => /\.tsx?$/.test(name));
  let writes = 0;
  for (const name of files) {
    const text = readFileSync(new URL(String(name).replaceAll("\\", "/"), from), "utf8");
    for (const [, key] of text.matchAll(/Storage\.setItem\(\s*([^,]+),/g)) {
      writes += 1;
      const named = /^["'`]/.test(key) ? key.slice(1) : new RegExp(`const ${key}\\b[^=]*=\\s*["'\`]([^"'\`]+)`).exec(text)?.[1];
      assert.match(named ?? "", /^pheasant/, `${name}: ${key}`);
    }
  }
  assert.ok(writes >= 10);
});
