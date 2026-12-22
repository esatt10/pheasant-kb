import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const css = readFileSync(new URL("../src/shell/floating.css", import.meta.url), "utf8");
const source = readFileSync(new URL("../src/shell/Floating.tsx", import.meta.url), "utf8");

const channel = (value) => (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
const luminance = (rgb) => {
  const [r, g, b] = rgb.map((value) => channel(value / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
};
const hex = (value) => [1, 3, 5].map((at) => parseInt(value.slice(at, at + 2), 16));
const over = (top, alpha, under) => top.map((value, at) => value * alpha + under[at] * (1 - alpha));

test("a floating icon stays readable over anything behind it, in both themes", () => {
  for (const block of [css.match(/:root \{([^}]+)\}/)[1], css.match(/:root\[data-theme="dark"\] \{([^}]+)\}/)[1]]) {
    const [, r, g, b, alpha] = block.match(/--float-bg: rgba\((\d+), (\d+), (\d+), ([\d.]+)\)/);
    const ink = hex(block.match(/--float-ink: (#[0-9a-f]{6})/)[1]);
    for (const behind of [[0, 0, 0], [255, 255, 255], [95, 107, 69], [156, 63, 47]]) {
      const ratio = contrast(ink, over([+r, +g, +b], +alpha, behind));
      assert.ok(ratio >= 4.5, `${ratio.toFixed(2)} over ${behind}`);
    }
  }
});

test("targets are 44px, named, clear of the notch, and solid when transparency is unwanted", () => {
  assert.match(css, /min-width: 44px;[\s\S]*height: 44px;/);
  assert.match(css, /safe-area-inset-left/);
  assert.match(css, /safe-area-inset-right/);
  assert.match(css, /prefers-reduced-transparency: reduce/);
  assert.match(source, /label: string;/);
  assert.match(source, /aria-label=\{name\}/);
});
