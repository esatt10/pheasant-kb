import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { submitAttachments } = await load("chat/attachmentSubmission.ts");

test("a deferred attachment keeps the knowledge base selected at dispatch", async () => {
  let selected = "kb-one";
  let finish;
  const encoded = new Promise((resolve) => { finish = resolve; });
  const calls = [];
  const result = submitAttachments([{ name: "change.patch" }], selected, () => encoded,
    async (documents, kb) => { calls.push({ documents, kb }); return "accepted"; });
  selected = "kb-two";
  finish("encoded-patch");
  assert.equal(await result, "accepted");
  assert.equal(calls[0].kb, "kb-one");
  assert.equal(calls[0].documents[0].relative_path, "change.patch");
});
