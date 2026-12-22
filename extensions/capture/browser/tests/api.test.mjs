import assert from "node:assert/strict";
import test from "node:test";
import { CHROMIUM_ID } from "../src/config.mjs";
import { call, endpoint, headersFor, NetworkError, outcomeOf } from "../src/api.mjs";

test("every region call names the extension and the protocol it speaks", () => {
  const headers = headersFor({ token: "t0k", clientId: CHROMIUM_ID });
  assert.equal(headers.Authorization, "Bearer t0k");
  assert.equal(headers["X-Pheasant-Extension"], CHROMIUM_ID);
  assert.equal(headers["X-Pheasant-Extension-Protocol"], "1");
});

test("the answer decides whether a capture is sent, retried or refused", () => {
  assert.equal(outcomeOf(200), "sent");
  assert.equal(outcomeOf(201), "sent");
  assert.equal(outcomeOf(401), "reauthorize");
  assert.equal(outcomeOf(429), "retry");
  assert.equal(outcomeOf(503), "retry");
  assert.equal(outcomeOf(422), "refused");
  assert.equal(outcomeOf(409), "refused");
});

test("paths resolve under the region address", () => {
  assert.equal(endpoint("https://r.example/kb", "/captures?url=x"), "https://r.example/kb/captures?url=x");
});

test("a call returns the status, the parsed body and the outcome", async () => {
  const seen = [];
  const fetchImpl = async (url, init) => {
    seen.push({ url, init });
    return new Response(JSON.stringify({ capture_id: "cap_1" }), { status: 200 });
  };
  const result = await call({
    region: "https://r.example",
    token: "tok",
    clientId: CHROMIUM_ID,
    method: "POST",
    path: "captures",
    body: { url: "https://a.example" },
    fetchImpl,
  });
  assert.deepEqual(result, { status: 200, ok: true, outcome: "sent", data: { capture_id: "cap_1" } });
  assert.equal(seen[0].url, "https://r.example/captures");
  assert.equal(seen[0].init.headers["X-Pheasant-Extension"], CHROMIUM_ID);
  assert.equal(JSON.parse(seen[0].init.body).url, "https://a.example");
});

test("a region that cannot be reached is a network error, not a refusal", async () => {
  const fetchImpl = async () => {
    throw new TypeError("Failed to fetch");
  };
  await assert.rejects(
    call({ region: "https://r.example", token: "t", clientId: CHROMIUM_ID, path: "captures", fetchImpl }),
    NetworkError,
  );
});
