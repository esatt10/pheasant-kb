import assert from "node:assert/strict";
import test from "node:test";
import { SCOPE } from "../src/config.mjs";
import { authorizeUrl, isExpired, parseRedirect, SignInError, tokensFrom, withSlash } from "../src/auth.mjs";
import { base64url, challengeOf, randomVerifier, sha256Hex } from "../src/pkce.mjs";

test("the PKCE challenge is the S256 of the verifier (RFC 7636 example)", async () => {
  const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
  assert.equal(await challengeOf(verifier), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});

test("a verifier is 64 URL-safe characters and differs each time", () => {
  const first = randomVerifier();
  assert.match(first, /^[A-Za-z0-9_-]{64}$/);
  assert.notEqual(first, randomVerifier());
  assert.equal(base64url(new Uint8Array([251, 255])), "-_8");
});

test("sha256Hex matches the known digest of the empty string", async () => {
  assert.equal(await sha256Hex(""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
});

test("the authorize request asks the region for a PKCE code for this client", () => {
  const url = new URL(
    authorizeUrl({
      region: "https://pheasant.example/kb",
      clientId: "ijgnafdhacinpdhinfnbennhfikcpdbm",
      redirectUri: "https://ijgnafdhacinpdhinfnbennhfikcpdbm.chromiumapp.org/",
      challenge: "CHALLENGE",
      state: "STATE",
    }),
  );
  assert.equal(url.origin + url.pathname, "https://pheasant.example/kb/authorize");
  assert.equal(url.searchParams.get("response_type"), "code");
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
  assert.equal(url.searchParams.get("scope"), SCOPE);
  assert.equal(url.searchParams.get("state"), "STATE");
  assert.equal(url.searchParams.get("client_id"), "ijgnafdhacinpdhinfnbennhfikcpdbm");
});

test("the redirect's code is returned only when the state matches", () => {
  assert.equal(parseRedirect("https://x.chromiumapp.org/?code=abc&state=s1", "s1"), "abc");
  assert.throws(() => parseRedirect("https://x.chromiumapp.org/?code=abc&state=other", "s1"), {
    code: "state_mismatch",
  });
  assert.throws(() => parseRedirect("https://x.chromiumapp.org/?state=s1", "s1"), { code: "no_code" });
  assert.throws(() => parseRedirect("https://x.chromiumapp.org/?error=access_denied&state=s1", "s1"), SignInError);
});

test("a renewal without a new refresh token keeps the one held", () => {
  const kept = tokensFrom({ access_token: "a2", expires_in: 3600 }, { refreshToken: "r1" }, 1000);
  assert.deepEqual(kept, { accessToken: "a2", refreshToken: "r1", expiresAt: 3_601_000 });
  const rotated = tokensFrom({ access_token: "a3", refresh_token: "r2", expires_in: 60 }, { refreshToken: "r1" }, 0);
  assert.equal(rotated.refreshToken, "r2");
});

test("a token is renewed a minute before it lapses", () => {
  const session = { accessToken: "a", expiresAt: 100_000 };
  assert.equal(isExpired(session, 30_000, 60_000), false);
  assert.equal(isExpired(session, 50_000, 60_000), true);
  assert.equal(isExpired(null, 0, 0), true);
});

test("a region address is given a trailing slash once", () => {
  assert.equal(withSlash(" https://r.example/ "), "https://r.example/");
  assert.equal(withSlash("https://r.example"), "https://r.example/");
});
