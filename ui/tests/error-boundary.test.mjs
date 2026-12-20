import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("the Answers panel never renders the stored object as a child", () => {
  const source = read("admin/AnswersPanel.tsx");
  assert.ok(!/\{data\.stored\}/.test(source));
  assert.ok(!/!data\.stored/.test(source));
  assert.match(source, /kept\.answers === 0/);
  assert.match(read("api/types.ts"), /stored: \{ answers: number; hits: number \}/);
});

test("the route outlet and each Admin tab sit inside an ErrorBoundary", () => {
  const app = read("App.tsx");
  assert.match(app, /<RouteBoundary>[\s\S]*<Routes>[\s\S]*<\/Routes>[\s\S]*<\/RouteBoundary>/);
  assert.match(app, /<ErrorBoundary key=\{pathname\}/);
  const admin = read("pages/AdminPage.tsx");
  assert.match(admin, /<ErrorBoundary key=\{current\.id\}[\s\S]*<AnswersPanel[\s\S]*<\/ErrorBoundary>/);
  assert.match(read("components/ErrorBoundary.tsx"), /Reload this view/);
});
