import assert from "node:assert/strict";
import test from "node:test";
import { FORM_FIELDS, stripFormFields } from "../src/clean.mjs";

function element(tag, attributes, children = []) {
  const node = {
    tag,
    attributes,
    children,
    parent: null,
    remove() {
      if (!this.parent) return;
      this.parent.children = this.parent.children.filter((child) => child !== this);
      this.parent = null;
    },
    querySelectorAll(selector) {
      const found = [];
      const walk = (parent) => {
        for (const child of parent.children) {
          if (matches(child, selector)) found.push(child);
          walk(child);
        }
      };
      walk(this);
      return found;
    },
  };
  for (const child of children) child.parent = node;
  return node;
}

function text(value) {
  return element("#text", { value });
}

function matches(node, selector) {
  return selector.split(",").map((part) => part.trim()).some((part) => {
    const attribute = /^\[([a-z-]+)\]$/.exec(part);
    if (attribute) return attribute[1] in node.attributes;
    return node.tag === part;
  });
}

function page() {
  return element("html", {}, [
    element("body", {}, [
      element("article", {}, [
        element("p", {}, [text("The quokka forages at dusk.")]),
        element("form", {}, [
          element("input", { value: "hunter2", type: "password" }),
          element("textarea", {}, [text("my secret draft")]),
          element("select", {}, [element("option", {}, [text("pick")])]),
        ]),
        element("div", { contenteditable: "true" }, [text("typed private words")]),
      ]),
      element("nav", {}, [text("Menu")]),
    ]),
  ]);
}

function words(node) {
  if (node.tag === "#text") return node.attributes.value;
  return node.children.map(words).join(" ");
}

test("form fields, text areas, selects and editable regions are removed", () => {
  const root = stripFormFields(page());
  const kept = words(root);
  assert.ok(kept.includes("The quokka forages at dusk."));
  assert.ok(kept.includes("Menu"));
  for (const secret of ["hunter2", "my secret draft", "pick", "typed private words"]) {
    assert.ok(!kept.includes(secret), `${secret} should not survive`);
  }
  assert.equal(root.querySelectorAll(FORM_FIELDS).length, 0);
});

test("a page with no form fields is left as it was", () => {
  const plain = element("html", {}, [element("body", {}, [element("p", {}, [text("hello")])])]);
  assert.equal(words(stripFormFields(plain)), "hello");
});
