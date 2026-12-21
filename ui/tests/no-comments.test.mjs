import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..", "..");
const ts = createRequire(path.join(root, "ui", "package.json"))("typescript");

const DIRECTIVE =
  /@ts-(expect-error|ignore|nocheck|check)|eslint-(disable|enable)|@vite-ignore|^\/\/\/\s*<(reference|amd)|webpackChunkName|webpackIgnore|prettier-ignore|istanbul|c8 ignore|@jsx|@__PURE__|#__PURE__|@license|@preserve|^\/\*!/;
const SCOPE = /^(ui\/src\/|ui\/tests\/|extensions\/[^/]+\/ui\/|extensions\/capture\/browser\/|ui\/ci-render\.mjs|ui\/vite\.config\.ts|table-worker\/)/;
const SOURCE = /\.(ts|tsx|mjs|js|cjs)$/;

function tracked() {
  return execFileSync("git", ["ls-files"], { cwd: root, encoding: "utf8", maxBuffer: 1 << 26 })
    .split("\n")
    .filter((f) => SCOPE.test(f) && SOURCE.test(f) && !f.endsWith(".d.ts") && !f.includes("node_modules"));
}

function kind(file) {
  if (file.endsWith(".tsx")) return ts.ScriptKind.TSX;
  return /\.(ts)$/.test(file) ? ts.ScriptKind.TS : ts.ScriptKind.JS;
}

export function commentsIn(text, file) {
  const found = [];
  const sf = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, kind(file));
  const seen = new Set();
  const note = (pos, end) => {
    if (seen.has(pos)) return;
    seen.add(pos);
    const body = text.slice(pos, end);
    if (pos === 0 && body.startsWith("#!")) return;
    if (DIRECTIVE.test(body)) return;
    found.push({ line: sf.getLineAndCharacterOfPosition(pos).line + 1, body });
  };
  const visit = (node) => {
    for (const r of ts.getLeadingCommentRanges(text, node.getFullStart()) ?? []) note(r.pos, r.end);
    for (const r of ts.getTrailingCommentRanges(text, node.getFullStart()) ?? []) note(r.pos, r.end);
    for (const child of node.getChildren(sf)) visit(child);
  };
  visit(sf);
  return found;
}

test("the check sees comments and lets directives through", () => {
  assert.equal(commentsIn("const a = 1; // why\n", "a.ts").length, 1);
  assert.equal(commentsIn("/* why */ const a = 1;\n", "a.ts").length, 1);
  assert.equal(commentsIn("const a = <div>{/* why */}</div>;\n", "a.tsx").length, 1);
  assert.equal(commentsIn("// @ts-expect-error\nconst a: number = 'x';\n", "a.ts").length, 0);
  assert.equal(commentsIn("// eslint-disable-next-line\nconst a = 1;\n", "a.ts").length, 0);
  assert.equal(commentsIn("const a = '// not a comment';\n", "a.ts").length, 0);
});

test("ui sources carry no comments (only tool directives)", () => {
  const offences = [];
  for (const file of tracked()) {
    for (const c of commentsIn(readFileSync(path.join(root, file), "utf8"), file)) {
      offences.push(`${file}:${c.line}: ${JSON.stringify(c.body.slice(0, 60))}`);
    }
  }
  assert.deepEqual(
    offences.slice(0, 40),
    [],
    `${offences.length} comment(s). Code carries none (CLAUDE.md rule 5); keep the reason in docs/ or the commit message.`,
  );
});
