import assert from "node:assert/strict";
import test from "node:test";
import { CHROMIUM_ID, CLIENT_HEADER, FIREFOX_ID, PROTOCOL_HEADER, PROTOCOL_VERSION, SCOPE } from "../src/config.mjs";

test("the protocol, scope and headers are the region's", () => {
  assert.equal(PROTOCOL_VERSION, 1);
  assert.equal(SCOPE, "pheasant");
  assert.equal(CLIENT_HEADER, "X-Pheasant-Extension");
  assert.equal(PROTOCOL_HEADER, "X-Pheasant-Extension-Protocol");
  assert.match(CHROMIUM_ID, /^[a-p]{32}$/);
  assert.match(FIREFOX_ID, /^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$/);
});
