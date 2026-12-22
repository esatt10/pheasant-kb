import { FIRST_RUN_PAGE, SPOOL_ALARM, SPOOL_PERIOD_MINUTES, STAR_TOAST_MS, TOKEN_SKEW_MS } from "./config.mjs";
import { authorizeUrl, isExpired, parseRedirect, SignInError, tokenForm, tokensFrom, withSlash } from "./auth.mjs";
import { call, endpoint, NetworkError } from "./api.mjs";
import { badgeFor, collectionState, titleFor, trailEventFor } from "./collection.mjs";
import { challengeOf, randomVerifier } from "./pkce.mjs";
import { createSpool, SpoolFull } from "./spool.mjs";
import { createStore } from "./store.mjs";
import { badgeForJobs, RENDER_WAIT_MS, runJob } from "./rescue.mjs";

const api = globalThis.browser ?? globalThis.chrome;
const store = createStore(api.storage.local);
const spool = createSpool(store);
const FORM = "application/x-www-form-urlencoded";
const DEFAULT_SETTINGS = { regionUrl: "", knowledgeBase: "", knowledgeBaseName: "", private: null };
const MENU_STAR = "pheasant-star";
const MENU_HIGHLIGHT = "pheasant-save-highlight";

class SignInRequired extends Error {
  constructor() {
    super("sign in to Pheasant first");
    this.name = "SignInRequired";
  }
}

function messageOf(error) {
  return error?.message || String(error);
}

async function settings() {
  return { ...DEFAULT_SETTINGS, ...(await store.read("settings", {})) };
}

async function saveSettings(patch) {
  const next = { ...(await settings()), ...patch };
  await store.write("settings", next);
  return next;
}

async function session() {
  return store.read("session", null);
}

async function refresh(current) {
  const { regionUrl } = await settings();
  let response;
  try {
    response = await fetch(endpoint(regionUrl, "token"), {
      method: "POST",
      headers: { "Content-Type": FORM },
      body: tokenForm({
        grant_type: "refresh_token",
        refresh_token: current.refreshToken,
        client_id: api.runtime.id,
      }),
    });
  } catch (error) {
    throw new NetworkError(messageOf(error));
  }
  if (response.status === 400 || response.status === 401) {
    await store.write("session", null);
    throw new SignInRequired();
  }
  if (!response.ok) throw new NetworkError(`the sign-in renewal failed (${response.status})`);
  const next = tokensFrom(await response.json(), current, Date.now());
  await store.write("session", next);
  return next.accessToken;
}

async function accessToken() {
  const current = await session();
  if (!current?.accessToken) throw new SignInRequired();
  if (!isExpired(current, Date.now(), TOKEN_SKEW_MS)) return current.accessToken;
  return refresh(current);
}

async function regionCall(method, path, body) {
  const { regionUrl } = await settings();
  if (!regionUrl) throw new Error("choose your region first");
  const send = (token) =>
    call({ region: regionUrl, token, clientId: api.runtime.id, method, path, body });
  const first = await send(await accessToken());
  if (first.outcome !== "reauthorize") return first;
  const current = await session();
  if (!current) throw new SignInRequired();
  return send(await refresh(current));
}

async function signIn(regionUrl) {
  const region = withSlash(regionUrl);
  await saveSettings({ regionUrl: region.replace(/\/$/, "") });
  const redirectUri = api.identity.getRedirectURL();
  const verifier = randomVerifier();
  const state = randomVerifier();
  const url = authorizeUrl({
    region,
    clientId: api.runtime.id,
    redirectUri,
    challenge: await challengeOf(verifier),
    state,
  });
  const redirect = await api.identity.launchWebAuthFlow({ url, interactive: true });
  const code = parseRedirect(redirect, state);
  let response;
  try {
    response = await fetch(endpoint(region, "token"), {
      method: "POST",
      headers: { "Content-Type": FORM },
      body: tokenForm({
        grant_type: "authorization_code",
        code,
        client_id: api.runtime.id,
        code_verifier: verifier,
        redirect_uri: redirectUri,
      }),
    });
  } catch (error) {
    throw new NetworkError(messageOf(error));
  }
  if (!response.ok) {
    throw new SignInError("token_refused", `the region refused the sign-in (${response.status})`);
  }
  await store.write("session", tokensFrom(await response.json(), null, Date.now()));
  const who = await regionCall("GET", "auth/me");
  await browserJobs();
  return { principal: who.data?.principal ?? "" };
}

async function signOut() {
  await store.write("session", null);
  return { signedIn: false };
}

async function pageUrlOf(tabId) {
  const [{ result }] = await api.scripting.executeScript({
    target: { tabId },
    func: () => ({ url: location.href, title: document.title }),
  });
  return result;
}

async function readPage(tabId) {
  let result = null;
  try {
    await api.scripting.executeScript({ target: { tabId }, files: ["page.js"] });
    [{ result }] = await api.scripting.executeScript({
      target: { tabId },
      func: () => {
        const page = globalThis.__pheasantPage;
        delete globalThis.__pheasantPage;
        return page ?? null;
      },
    });
  } catch {
    result = null;
  }
  if (!result) throw new Error("this page cannot be captured");
  return result;
}

async function queue(payload) {
  try {
    await spool.add(payload);
    return { ok: true, queued: true };
  } catch (error) {
    if (error instanceof SpoolFull) return { ok: false, error: messageOf(error) };
    throw error;
  }
}

async function submit(payload) {
  try {
    const result = await regionCall("POST", "captures", payload);
    if (result.outcome === "sent") return { ok: true, capture: result.data };
    if (result.outcome === "refused") {
      return { ok: false, status: result.status, error: messageOf(result.data?.detail ?? result.data) };
    }
    return queue(payload);
  } catch (error) {
    if (error instanceof NetworkError) return queue(payload);
    throw error;
  }
}

async function captureNow({
  tabId,
  note = "",
  withSelection = false,
  highlights,
  knowledgeBase,
  isPrivate,
  origin = "capture",
}) {
  const cfg = await settings();
  const page = await readPage(tabId);
  const marks =
    highlights ??
    (withSelection && page.highlight
      ? [{ exact: page.highlight.exact, prefix: page.highlight.prefix, suffix: page.highlight.suffix, note: "" }]
      : []);
  const payload = {
    url: page.url,
    title: page.title,
    html: page.html,
    note,
    highlights: marks,
    origin,
    knowledge_base: knowledgeBase ?? (cfg.knowledgeBase || null),
    private: (isPrivate ?? cfg.private) === true ? true : null,
  };
  return submit(payload);
}

async function existingFor(url) {
  try {
    const found = await regionCall("GET", `captures?url=${encodeURIComponent(url)}&limit=1`);
    const first = found.data?.captures?.[0];
    if (!first) return null;
    const detail = await regionCall("GET", `captures/${encodeURIComponent(first.capture_id)}`);
    return detail.data ?? first;
  } catch (error) {
    if (error instanceof NetworkError) return null;
    throw error;
  }
}

async function star(tabId) {
  const { url } = await pageUrlOf(tabId);
  const existing = await existingFor(url);
  const outcome = await captureNow({ tabId, note: existing?.note ?? "" });
  if (outcome.ok) {
    await store.write("lastStar", {
      captureId: outcome.capture?.capture_id ?? null,
      knowledgeBase: outcome.capture?.knowledge_base ?? null,
      queued: Boolean(outcome.queued),
      at: Date.now(),
    });
    await api.action.setBadgeText({ tabId, text: "★" });
  }
  return outcome;
}

async function save({ tabId, note, isPrivate }) {
  return captureNow({
    tabId,
    note: note ?? "",
    withSelection: true,
    isPrivate: typeof isPrivate === "boolean" ? isPrivate : undefined,
  });
}

async function undo(captureId) {
  const removed = await regionCall("DELETE", `captures/${encodeURIComponent(captureId)}`);
  if (removed.outcome !== "sent") return { ok: false, status: removed.status };
  await store.write("lastStar", null);
  return { ok: true };
}

async function changeKb({ tabId, captureId, knowledgeBase }) {
  const current = await regionCall("GET", `captures/${encodeURIComponent(captureId)}`);
  if (!current.ok) return { ok: false, status: current.status };
  const highlights = (current.data.highlight_items ?? []).map((mark) => ({
    exact: mark.exact,
    prefix: mark.prefix ?? "",
    suffix: mark.suffix ?? "",
    note: mark.note ?? "",
  }));
  const moved = await captureNow({
    tabId,
    note: current.data.note ?? "",
    highlights,
    knowledgeBase,
  });
  if (!moved.ok || moved.queued) return moved;
  if (moved.capture.capture_id !== captureId) {
    await regionCall("DELETE", `captures/${encodeURIComponent(captureId)}`);
  }
  await store.write("lastStar", {
    captureId: moved.capture.capture_id,
    knowledgeBase: moved.capture.knowledge_base,
    queued: false,
    at: Date.now(),
  });
  return moved;
}

async function collectionOf() {
  const cfg = await settings();
  const signedIn = Boolean(await session());
  if (!signedIn || !cfg.regionUrl) return "off";
  try {
    const response = await regionCall("GET", "trail/settings");
    if (!response.ok) return "off";
    return collectionState({
      signedIn,
      regionUrl: cfg.regionUrl,
      collecting: Boolean(response.data?.collectors?.extension),
      paused: Boolean(response.data?.paused),
      pausedUntil: response.data?.paused_until ?? null,
    });
  } catch {
    return "off";
  }
}

async function pauseCollection(paused) {
  const response = await regionCall("PUT", "trail/settings", { paused: Boolean(paused) });
  if (!response.ok) return { ok: false, status: response.status };
  return { ok: true, paused: Boolean(response.data?.paused) };
}

async function notWork(tabId) {
  const { url } = await pageUrlOf(tabId);
  const listed = await regionCall("GET", "trail?limit=500");
  if (!listed.ok) return { ok: false, status: listed.status };
  const event = trailEventFor(listed.data?.events, url);
  if (!event) return { ok: false, status: 404, reason: "not_in_trail" };
  const removed = await regionCall("POST", `trail/${encodeURIComponent(event.event_id)}/remove`);
  return removed.ok ? { ok: true } : { ok: false, status: removed.status };
}

async function statusFor(tabId) {
  const cfg = await settings();
  const base = {
    signedIn: Boolean(await session()),
    regionUrl: cfg.regionUrl,
    knowledgeBase: cfg.knowledgeBase,
    knowledgeBaseName: cfg.knowledgeBaseName,
    private: cfg.private,
    spool: (await spool.list()).length,
  };
  if (!base.signedIn || !cfg.regionUrl || tabId === undefined) {
    return { ...base, starred: false, highlights: [], toast: null, trail: await collectionOf() };
  }
  const page = await pageUrlOf(tabId);
  const existing = await existingFor(page.url);
  const trail = await collectionOf();
  await api.action.setBadgeText({ tabId, text: badgeFor(trail, Boolean(existing)) });
  await api.action.setTitle({ tabId, title: titleFor(trail) });
  const last = await store.read("lastStar", null);
  const fresh = last && Date.now() - last.at < STAR_TOAST_MS ? last : null;
  return {
    ...base,
    url: page.url,
    title: page.title,
    starred: Boolean(existing),
    captureId: existing?.capture_id ?? null,
    note: existing?.note ?? "",
    highlights: (existing?.highlight_items ?? []).map((mark) => ({
      seq: mark.seq,
      exact: mark.exact,
      note: mark.note ?? "",
    })),
    toast: fresh,
  };
}

async function flush() {
  const cfg = await settings();
  if (!cfg.regionUrl || !(await session())) return { sent: 0, refused: 0, kept: 0 };
  return spool.replay(async (payload) => (await regionCall("POST", "captures", payload)).outcome);
}

async function knowledgeBases() {
  const listed = await regionCall("GET", "knowledge-bases");
  if (!listed.ok) throw new Error(`the region listed no knowledge bases (${listed.status})`);
  return (listed.data.knowledge_bases ?? []).map((entry) => ({
    id: entry.id,
    name: entry.name ?? entry.id,
  }));
}

async function chooseKnowledgeBase({ knowledgeBase, name, create, visibility }) {
  const made = await regionCall("PUT", "me/default-knowledge-base", {
    knowledge_base: create ? null : knowledgeBase,
    create: Boolean(create),
    name: create ? name : null,
    visibility: create ? visibility ?? "private" : null,
  });
  if (!made.ok) throw new Error(messageOf(made.data?.detail ?? made.data));
  const id = made.data?.knowledge_base ?? knowledgeBase ?? name;
  await saveSettings({
    knowledgeBase: id,
    knowledgeBaseName: name ?? id,
    ...(visibility ? { private: visibility === "private" ? true : null } : {}),
  });
  return { knowledgeBase: id };
}

async function activeTabId() {
  const [tab] = await api.tabs.query({ active: true, currentWindow: true });
  return tab?.id;
}

async function ask(captureId) {
  const { regionUrl } = await settings();
  await api.tabs.create({ url: `${withSlash(regionUrl)}?capture=${encodeURIComponent(captureId)}` });
  return { ok: true };
}

async function browserJobs() {
  const listed = await regionCall("GET", "me/browser-jobs");
  const jobs = listed.ok ? listed.data?.jobs ?? [] : [];
  await api.action.setBadgeText({ text: badgeForJobs(jobs) });
  return { jobs };
}

async function renderInBackgroundTab(url) {
  const tab = await api.tabs.create({ url, active: false });
  try {
    const started = Date.now();
    while (Date.now() - started < RENDER_WAIT_MS) {
      const current = await api.tabs.get(tab.id);
      if (current.status === "complete") break;
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    const [result] = await api.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => document.documentElement.outerHTML,
    });
    return result?.result ?? "";
  } finally {
    await api.tabs.remove(tab.id);
  }
}

async function rescue(job) {
  const outcome = await runJob({
    call: ({ method, path, body }) => regionCall(method, path, body),
    permissions: api.permissions,
    job,
    render: renderInBackgroundTab,
  });
  await browserJobs();
  return outcome;
}

async function rescueAll(jobs) {
  const results = [];
  for (const job of jobs ?? []) {
    try {
      results.push(await rescue(job));
    } catch (error) {
      results.push({ outcome: "error", error: messageOf(error) });
    }
  }
  return { results };
}

async function handle(message) {
  switch (message?.type) {
    case "state":
      return statusFor(undefined);
    case "status":
      return statusFor(message.tabId);
    case "signIn":
      return signIn(message.regionUrl);
    case "signOut":
      return signOut();
    case "settings":
      return saveSettings(message.patch ?? {});
    case "knowledgeBases":
      return { knowledgeBases: await knowledgeBases() };
    case "chooseKnowledgeBase":
      return chooseKnowledgeBase(message);
    case "save":
      return save(message);
    case "star":
      return star(message.tabId);
    case "undo":
      return undo(message.captureId);
    case "changeKb":
      return changeKb(message);
    case "askNow":
      return ask(message.captureId);
    case "flush":
      return flush();
    case "pause":
      return pauseCollection(message.paused);
    case "notWork":
      return notWork(message.tabId);
    case "browserJobs":
      return browserJobs();
    case "rescue":
      return rescue(message.job);
    case "rescueAll":
      return rescueAll(message.jobs);
    default:
      throw new Error(`unknown request "${message?.type}"`);
  }
}

async function runCommand(command) {
  const tabId = await activeTabId();
  if (tabId === undefined) return;
  if (command === "save") await save({ tabId, note: "" });
  if (command === "star") await star(tabId);
}

function installMenus() {
  api.contextMenus.removeAll(() => {
    api.contextMenus.create({ id: MENU_STAR, title: "Star this page", contexts: ["page", "selection"] });
    api.contextMenus.create({
      id: MENU_HIGHLIGHT,
      title: "Save selection to Pheasant",
      contexts: ["selection"],
    });
  });
  api.alarms.create(SPOOL_ALARM, { periodInMinutes: SPOOL_PERIOD_MINUTES });
}

api.runtime.onInstalled.addListener((details) => {
  installMenus();
  if (details.reason === "install") api.tabs.create({ url: api.runtime.getURL(FIRST_RUN_PAGE) });
});

api.runtime.onStartup.addListener(installMenus);

api.contextMenus.onClicked.addListener((info, tab) => {
  if (tab?.id === undefined) return;
  if (info.menuItemId === MENU_STAR) star(tab.id);
  if (info.menuItemId === MENU_HIGHLIGHT) save({ tabId: tab.id, note: "" });
});

api.commands.onCommand.addListener((command) => {
  runCommand(command);
});

api.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === SPOOL_ALARM) flush();
});

api.runtime.onMessage.addListener((message, _sender, reply) => {
  handle(message).then(
    (result) => reply({ ok: true, ...result }),
    (error) => reply({ ok: false, error: messageOf(error), code: error?.code ?? error?.name }),
  );
  return true;
});

