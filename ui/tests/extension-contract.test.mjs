import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const UI_SRC = join(ROOT, "ui", "src");

function pluginRoutes(extension) {
  const text = readFileSync(join(ROOT, "extensions", extension, "src", `pheasant_${extension}`, "plugin.py"), "utf8");
  const match = text.match(/ui_routes=\(([^)]*)\)|UI_ROUTES = \(([^)]*)\)/);
  assert.ok(match, `${extension} declares ui routes`);
  return [...(match[1] ?? match[2]).matchAll(/"([^"]+)"/g)].map((m) => m[1]);
}

function uiRoutes(extension) {
  const text = readFileSync(join(ROOT, "extensions", extension, "ui", "extension.tsx"), "utf8");
  return [...text.matchAll(/\{ path: "([^"]+)", label: "[^"]*", Page: \w+ \}/g)].map((m) => m[1]);
}

for (const [extension, id] of [["gtm", "gtm"], ["workplace", "workplace"], ["capture", "capture"]]) {
  test(`${id} ships a UI contribution on apiVersion 1 with lazy pages`, () => {
    const file = join(ROOT, "extensions", extension, "ui", "extension.tsx");
    assert.ok(existsSync(file), `${file} exists`);
    const text = readFileSync(file, "utf8");
    assert.match(text, new RegExp(`id: "${id}"`));
    assert.match(text, /apiVersion: 1/);
    assert.match(text, /satisfies UiExtension/);
    assert.match(text, /lazy\(/);
  });

  test(`${id}'s UI routes are the routes its Python plugin declares`, () => {
    const declared = pluginRoutes(extension).sort();
    const routes = uiRoutes(extension).sort();
    assert.deepEqual(routes, declared);
    for (const path of routes) assert.match(path, /^(\/[a-z][a-z0-9-]*)+$/);
  });
}

test("the three contributions have distinct route paths", () => {
  const all = ["gtm", "workplace", "capture"].flatMap((extension) => uiRoutes(extension));
  assert.equal(new Set(all).size, all.length);
});

test("the main UI does not import an extension directly; it loads them through the virtual module", () => {
  const offenders = [];
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(tsx?|jsx?)$/.test(entry.name)) {
        if (/from\s+["'][^"']*extensions\//.test(readFileSync(full, "utf8"))) offenders.push(full);
      }
    }
  };
  walk(UI_SRC);
  assert.deepEqual(offenders, []);
});

test("the capture extension's Python routes match the list the browser extension opens", () => {
  const plugin = readFileSync(join(ROOT, "extensions", "capture", "src", "pheasant_capture", "plugin.py"), "utf8");
  assert.match(plugin, /ui_routes=UI_ROUTES/);
  assert.match(plugin, /UI_ROUTES = \(\s*"\/captures",\s*"\/trail",\s*"\/agent-research",/);
});
