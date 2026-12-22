export function collectionState({ signedIn, regionUrl, collecting, paused, pausedUntil, now = Date.now() }) {
  if (!signedIn || !regionUrl || !collecting) return "off";
  if (paused || (pausedUntil && Date.parse(pausedUntil) > now)) return "paused";
  return "noticing";
}

const BADGE = { off: "", noticing: "•", paused: "II" };
const TITLE = {
  off: "Pheasant capture: not collecting from this browser",
  noticing: "Pheasant capture: noticing the pages you read",
  paused: "Pheasant capture: collection paused",
};
const TEXT = {
  off: "Not collecting from this browser.",
  noticing: "Noticing the pages you read.",
  paused: "Collection is paused.",
};

export function badgeFor(state, starred) {
  return starred ? "★" : (BADGE[state] ?? "");
}

export function titleFor(state) {
  return TITLE[state] ?? TITLE.off;
}

export function collectionText(state) {
  return TEXT[state] ?? TEXT.off;
}

export function trailEventFor(events, url) {
  let found = null;
  for (const event of events ?? []) {
    if (event.url !== url) continue;
    if (!found || String(event.at) > String(found.at)) found = event;
  }
  return found;
}
