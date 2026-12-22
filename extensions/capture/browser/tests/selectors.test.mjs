import assert from "node:assert/strict";
import test from "node:test";
import { CONTEXT_CHARS } from "../src/config.mjs";
import { locate, quote } from "../src/selectors.mjs";

const TEXT = "The quokka forages for leaves at dusk. Later the quokka sleeps in the shade.";

test("a quote carries up to 32 characters of context on each side", () => {
  const at = TEXT.indexOf("forages");
  const selector = quote("forages for leaves", TEXT.slice(0, at), TEXT.slice(at + 19));
  assert.equal(selector.exact, "forages for leaves");
  assert.equal(selector.prefix, TEXT.slice(0, at).slice(-CONTEXT_CHARS));
  assert.equal(selector.suffix, TEXT.slice(at + 19).slice(0, CONTEXT_CHARS));
  assert.ok(selector.prefix.length <= CONTEXT_CHARS && selector.suffix.length <= CONTEXT_CHARS);
});

test("a quote finds its text again after the page is re-read", () => {
  const at = TEXT.indexOf("forages");
  const selector = quote("forages for leaves", TEXT.slice(0, at), TEXT.slice(at + 19));
  assert.equal(locate(TEXT, selector), at);
});

test("repeated text is told apart by its context", () => {
  const second = TEXT.lastIndexOf("quokka");
  const selector = quote("quokka", TEXT.slice(0, second), TEXT.slice(second + 6));
  assert.equal(locate(TEXT, selector), second);
  const first = quote("quokka", TEXT.slice(0, 4), TEXT.slice(10));
  assert.equal(locate(TEXT, first), TEXT.indexOf("quokka"));
});

test("a quote whose text moved is found where it now sits", () => {
  const selector = quote("sleeps in the shade", "Later the quokka ", ".");
  const edited = `A new opening sentence. ${TEXT}`;
  assert.equal(locate(edited, selector), edited.indexOf("sleeps in the shade"));
});

test("a quote whose text is gone is not found", () => {
  assert.equal(locate(TEXT, quote("kangaroo", "", "")), -1);
  assert.equal(locate(TEXT, quote("", "", "")), -1);
});
