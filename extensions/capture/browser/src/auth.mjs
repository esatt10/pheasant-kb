import { SCOPE } from "./config.mjs";

export function authorizeUrl({ region, clientId, redirectUri, challenge, state }) {
  const url = new URL("authorize", withSlash(region));
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: clientId,
    redirect_uri: redirectUri,
    code_challenge: challenge,
    code_challenge_method: "S256",
    state,
    scope: SCOPE,
  }).toString();
  return url.href;
}

export function parseRedirect(redirect, expectedState) {
  const url = new URL(redirect);
  const error = url.searchParams.get("error");
  if (error) throw new SignInError(error, url.searchParams.get("error_description") || error);
  const code = url.searchParams.get("code");
  if (!code) throw new SignInError("no_code", "the sign-in did not return a code");
  if (url.searchParams.get("state") !== expectedState) {
    throw new SignInError("state_mismatch", "the sign-in answer did not match this request");
  }
  return code;
}

export function tokenForm(fields) {
  return new URLSearchParams(fields).toString();
}

export function tokensFrom(body, previous, now) {
  return {
    accessToken: body.access_token,
    refreshToken: body.refresh_token || previous?.refreshToken || "",
    expiresAt: now + Number(body.expires_in || 3600) * 1000,
  };
}

export class SignInError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "SignInError";
    this.code = code;
  }
}

export function withSlash(region) {
  const text = String(region || "").trim().replace(/\/+$/, "");
  return `${text}/`;
}

export function isExpired(session, now, skewMs) {
  return !session?.accessToken || session.expiresAt - skewMs <= now;
}
