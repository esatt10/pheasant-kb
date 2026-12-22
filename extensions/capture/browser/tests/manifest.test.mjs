import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { CHROMIUM_ID, FIREFOX_ID } from "../src/config.mjs";
import { manifestFor, PERMISSIONS } from "../src/manifest.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..", "..", "..");

export function extensionIdOf(key) {
  const digest = createHash("sha256").update(Buffer.from(key, "base64")).digest("hex");
  return [...digest.slice(0, 32)].map((digit) => String.fromCharCode(97 + parseInt(digit, 16))).join("");
}

test("the Chromium key gives the pinned extension id", () => {
  const chromium = manifestFor("chromium");
  assert.equal(extensionIdOf(chromium.key), CHROMIUM_ID);
});

test("the pinned ids match the region's identity module", () => {
  const identity = readFileSync(path.join(repo, "src", "pheasant", "config", "identity.py"), "utf8");
  assert.ok(identity.includes(`PINNED_CHROMIUM_EXTENSION_ID = "${CHROMIUM_ID}"`));
  assert.ok(identity.includes(`PINNED_FIREFOX_EXTENSION_ID = "${FIREFOX_ID}"`));
});

test("Firefox names the gecko id and runs an event page module", () => {
  const firefox = manifestFor("firefox");
  assert.equal(firefox.browser_specific_settings.gecko.id, FIREFOX_ID);
  assert.equal(firefox.key, undefined);
  assert.deepEqual(firefox.background, { scripts: ["background.js"], type: "module" });
});

test("both browsers refuse incognito and ask for no cookies", () => {
  for (const browser of ["chromium", "firefox"]) {
    const manifest = manifestFor(browser);
    assert.equal(manifest.incognito, "not_allowed");
    assert.ok(!manifest.permissions.includes("cookies"));
    assert.ok(!manifest.permissions.includes("webRequest"));
    assert.deepEqual(manifest.host_permissions, []);
    assert.equal(manifest.manifest_version, 3);
  }
});

test("the permissions are the ones the flows use, and no more", () => {
  assert.deepEqual(
    [...PERMISSIONS].sort(),
    ["activeTab", "alarms", "contextMenus", "identity", "scripting", "storage"],
  );
  assert.deepEqual(manifestFor("chromium").permissions, PERMISSIONS);
});

test("the shortcuts are Ctrl+Shift+S to save and Alt+Shift+F to star", () => {
  const { commands } = manifestFor("chromium");
  assert.equal(commands.save.suggested_key.default, "Ctrl+Shift+S");
  assert.equal(commands.star.suggested_key.default, "Alt+Shift+F");
});

test("a test build adds only the host it names", () => {
  const manifest = manifestFor("chromium", { testHosts: ["*://127.0.0.1/*"] });
  assert.deepEqual(manifest.host_permissions, ["*://127.0.0.1/*"]);
  assert.equal(extensionIdOf(manifest.key), CHROMIUM_ID);
});

test("an unknown browser is refused", () => {
  assert.throws(() => manifestFor("safari"), /unknown browser/);
});

test("the region's host is granted at sign-in, never at install", () => {
  for (const browser of ["chromium", "firefox"]) {
    const manifest = manifestFor(browser);
    assert.deepEqual(manifest.host_permissions, []);
    assert.ok(manifest.optional_host_permissions.includes("https://*/*"));
    assert.ok(!manifest.optional_host_permissions.includes("<all_urls>"));
  }
});
