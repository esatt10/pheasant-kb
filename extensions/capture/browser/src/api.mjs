import { CLIENT_HEADER, PROTOCOL_HEADER, PROTOCOL_VERSION } from "./config.mjs";
import { withSlash } from "./auth.mjs";

export class NetworkError extends Error {
  constructor(message) {
    super(message);
    this.name = "NetworkError";
  }
}

export function headersFor({ token, clientId }) {
  return {
    "Content-Type": "application/json",
    Accept: "application/json",
    Authorization: `Bearer ${token}`,
    [CLIENT_HEADER]: clientId,
    [PROTOCOL_HEADER]: String(PROTOCOL_VERSION),
  };
}

export function outcomeOf(status) {
  if (status >= 200 && status < 300) return "sent";
  if (status === 401) return "reauthorize";
  if (status === 408 || status === 429 || status >= 500) return "retry";
  return "refused";
}

export function endpoint(region, path) {
  return new URL(path.replace(/^\/+/, ""), withSlash(region)).href;
}

export async function call({ region, token, clientId, method = "GET", path, body, fetchImpl }) {
  const fetcher = fetchImpl ?? globalThis.fetch;
  let response;
  try {
    response = await fetcher(endpoint(region, path), {
      method,
      headers: headersFor({ token, clientId }),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    throw new NetworkError(error?.message || "the region could not be reached");
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  return { status: response.status, ok: response.ok, outcome: outcomeOf(response.status), data };
}
