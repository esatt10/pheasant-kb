import { copyFile, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { deflateSync } from "node:zlib";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..", "..");
const esbuild = createRequire(path.join(repo, "ui", "package.json"))("esbuild");
const { manifestFor } = await import(pathToFileURL(path.join(here, "src", "manifest.mjs")).href);

const args = process.argv.slice(2);
const hostAt = args.indexOf("--test-host");
const testHost = hostAt >= 0 ? args[hostAt + 1] : null;

const pyproject = await readFile(path.join(here, "..", "pyproject.toml"), "utf8");
const version = /^version = "([^"]+)"/m.exec(pyproject)?.[1] ?? "0.0.0";

const targets = [
  { browser: "chromium", out: "chromium" },
  { browser: "firefox", out: "firefox" },
];
if (testHost) {
  targets.push({ browser: "chromium", out: "chromium-test", testHosts: [`*://${testHost}/*`] });
}

const TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(bytes) {
  let c = 0xffffffff;
  for (const byte of bytes) c = TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const name = Buffer.from(type, "ascii");
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([name, data])));
  return Buffer.concat([length, name, data, crc]);
}

function png(size) {
  const pixel = [0x2f, 0x6f, 0x5e, 0xff];
  const row = Buffer.from([0, ...Array.from({ length: size }, () => pixel).flat()]);
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8;
  header[9] = 6;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk("IHDR", header),
    pngChunk("IDAT", deflateSync(Buffer.concat(Array.from({ length: size }, () => row)))),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

async function build({ browser, out, testHosts = [] }) {
  const dir = path.join(here, "dist", out);
  await rm(dir, { recursive: true, force: true });
  await mkdir(path.join(dir, "icons"), { recursive: true });
  const common = { bundle: true, platform: "browser", target: "es2022", outdir: dir, logLevel: "warning" };
  await esbuild.build({
    ...common,
    entryPoints: {
      background: path.join(here, "src", "background.mjs"),
      popup: path.join(here, "src", "popup.mjs"),
    },
    format: "esm",
  });
  await esbuild.build({
    ...common,
    entryPoints: { page: path.join(here, "src", "page.mjs") },
    format: "iife",
  });
  await copyFile(path.join(here, "static", "popup.html"), path.join(dir, "popup.html"));
  await copyFile(path.join(here, "static", "popup.css"), path.join(dir, "popup.css"));
  const manifest = manifestFor(browser, { version, testHosts });
  await writeFile(path.join(dir, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`);
  for (const size of [16, 32, 48, 128]) {
    await writeFile(path.join(dir, "icons", `${size}.png`), png(size));
  }
  return dir;
}

for (const target of targets) {
  const dir = await build(target);
  console.log(`built ${path.relative(repo, dir)}`);
}
