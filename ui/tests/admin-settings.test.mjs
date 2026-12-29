import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { choiceLabel, originSays, orders, readMany, readNumber, settle, spanSays, valueSays } = await load("admin/settingsModel.ts");

const areas = [
  { id: "people", label: "People and access", says: "", pages: [{ id: "access", label: "Access" }] },
  { id: "agents", label: "Agents", says: "", pages: [{ id: "sessions", label: "Session defaults" }, { id: "agents", label: "Agents over A2A" }] },
  { id: "answers", label: "Answers", says: "", pages: [{ id: "models", label: "Models" }, { id: "web", label: "Web search" }, { id: "answers", label: "Kept" }] },
  { id: "spending", label: "Spending", says: "", pages: [{ id: "usage", label: "Usage" }, { id: "limits", label: "Limits" }, { id: "telemetry", label: "Telemetry" }] },
  { id: "system", label: "System", says: "", pages: [{ id: "health", label: "Health" }, { id: "config", label: "Configuration" }, { id: "controls", label: "Kill switch" }] },
];
const setting = (more) => ({ name: "x.y", label: "Y", says: "", kind: "number", choices: [], unit: "", value: 1, default: 1, origin: "built_in", changed: false, ...more });

test("ADM-2: every old Admin address opens its page in the new areas", () => {
  const at = (asked, extra = []) => settle(areas, asked, extra);
  assert.deepEqual(at("web-search"), { area: "answers", page: "web" });
  assert.deepEqual(at("telemetry"), { area: "spending", page: "telemetry" });
  assert.deepEqual(at("controls"), { area: "system", page: "controls" });
  assert.deepEqual(at("agents"), { area: "agents", page: "agents" });
  assert.deepEqual(at("answers"), { area: "answers", page: "answers" });
  assert.deepEqual(at("gtm:telemetry", [{ id: "gtm:telemetry" }]), { area: "apps", page: "gtm:telemetry" });
  assert.deepEqual(at("spending"), { area: "spending", page: "usage" });
  assert.deepEqual(at(null), { area: "people", page: "access" });
  assert.deepEqual(at("nothing-like-it"), { area: "people", page: "access" });
});

test("a value reads as a person would say it", () => {
  assert.equal(spanSays(86400), "1 day");
  assert.equal(spanSays(7200), "2 hours");
  assert.equal(spanSays(90), "");
  assert.equal(valueSays(setting({ unit: "dollars" }), 1500), "$1,500");
  assert.equal(valueSays(setting({ unit: "days" }), 14), "14 days");
  assert.equal(valueSays(setting({ kind: "switch" }), false), "Off");
  assert.equal(valueSays(setting({ kind: "many" }), []), "None");
  assert.equal(valueSays(setting({ kind: "choice", labels: { a: "Model A" } }), "a"), "Model A");
  assert.equal(valueSays(setting({}), null), "Not set");
  assert.equal(choiceLabel(setting({ name: "agent_session.web" }), "off"), "Off");
  assert.equal(choiceLabel(setting({ name: "web_research.mode" }), "always"), "On every answer");
});

test("a changed value names the standard one, a locked one says so", () => {
  assert.equal(originSays(setting({ origin: "workspace", value: 30, default: 14, unit: "days" })), "Changed. Standard is 14 days");
  assert.equal(originSays(setting({ origin: "lock" })), "Locked by an Admin");
  assert.equal(originSays(setting({})), "Standard");
});

test("typed values keep their kind and an empty one resets", () => {
  assert.equal(readNumber(" 12.5 "), 12.5);
  assert.equal(readNumber(""), null);
  assert.equal(readNumber("many"), undefined);
  assert.deepEqual(readMany(setting({ kind: "many", default: [60, 300] }), "30, 90"), [30, 90]);
  assert.deepEqual(readMany(setting({ kind: "many", default: [] }), "a, b"), ["a", "b"]);
  assert.deepEqual(orders(["searxng", "exa"]), [["searxng"], ["searxng", "exa"], ["exa"], ["exa", "searxng"]]);
});
