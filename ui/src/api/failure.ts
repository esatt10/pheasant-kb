const AWAY = new Set([502, 503, 504]);

export function failed(response: Pick<Response, "status" | "statusText">): string {
  if (AWAY.has(response.status))
    return "pheasant is not answering right now. It may be restarting, which takes about a minute.";
  return `${response.status} ${response.statusText}`.trim();
}
