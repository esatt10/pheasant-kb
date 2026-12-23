import { existsSync, readFileSync } from "node:fs";
import ts from "typescript";

function dataUrl(file) {
  const source = readFileSync(file, "utf8");
  const code = ts
    .transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2021 } })
    .outputText.replace(/(from\s+)"(\.{1,2}\/[^"]+)"/g, (whole, from, specifier) => {
      const imported = new URL(`${specifier}.ts`, file);
      return existsSync(imported) ? `${from}"${dataUrl(imported)}"` : whole;
    });
  return `data:text/javascript;base64,${Buffer.from(code).toString("base64")}`;
}

export async function load(path) {
  return import(dataUrl(new URL(`../src/${path}`, import.meta.url)));
}
