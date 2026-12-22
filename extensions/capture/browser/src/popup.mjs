import { collectionText } from "./collection.mjs";
import { jobsSummary, originPattern, prompt, rescueText } from "./rescue.mjs";
const api = globalThis.browser ?? globalThis.chrome;
const app = document.getElementById("app");
const params = new URLSearchParams(location.search);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof node[key] !== "function" && key !== "list") node[key] = value;
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child);
  }
  return node;
}

async function send(message) {
  const reply = await api.runtime.sendMessage(message);
  if (!reply?.ok) throw new Error(reply?.error || "Pheasant did not answer");
  return reply;
}

function notice(text) {
  return el("p", { class: "notice", role: "status", text });
}

function button(label, onclick, extra = {}) {
  return el("button", { type: "button", onclick, ...extra }, label);
}

async function requestRegion(regionUrl) {
  const address = new URL(regionUrl);
  const origins = [`${address.protocol}//${address.hostname}/*`];
  if (await api.permissions.contains({ origins })) return;
  if (!(await api.permissions.request({ origins }))) {
    throw new Error("Pheasant needs permission to reach this region");
  }
}

async function activeTab() {
  const [tab] = await api.tabs.query({ active: true, currentWindow: true });
  return tab;
}

function spoolLine(state) {
  if (!state.spool) return null;
  return el(
    "p",
    { class: "spool" },
    `${state.spool} capture${state.spool === 1 ? "" : "s"} waiting to reach the region. `,
    button("Send now", async () => {
      await send({ type: "flush" });
      render();
    }),
  );
}

function renderSetup(state, note) {
  const region = el("input", {
    type: "url",
    id: "region",
    placeholder: "https://your-pheasant.example",
    value: state.regionUrl || "",
  });
  const choose = el("section", { class: "setup", "aria-label": "First run" });
  choose.append(el("h1", { text: "Set up Pheasant capture" }));
  choose.append(
    el("ol", {},
      el("li", {}, "Your region", el("div", {}, region)),
      el("li", {}, "Sign in", el("div", {}, button("Sign in with Microsoft", async () => {
        try {
          await requestRegion(region.value.trim());
          await send({ type: "signIn", regionUrl: region.value.trim() });
          render("Signed in.");
        } catch (error) {
          render(error.message);
        }
      }))),
      state.signedIn && !state.knowledgeBase ? knowledgeBaseStep(state) : null,
      el("li", {}, "What uploads",
        el("p", { class: "muted" }, "Pages you save or star. Pages you only browse are not uploaded.")),
    ),
  );
  if (note) choose.append(notice(note));
  app.replaceChildren(choose);
}

function knowledgeBaseStep(state) {
  const pick = el("select", { id: "kb" });
  const visible = el("fieldset", { class: "visibility" },
    el("legend", {}, "Your captures"),
    el("label", {}, el("input", { type: "radio", name: "visibility", value: "private", checked: true }), " Private to me"),
    el("label", {}, el("input", { type: "radio", name: "visibility", value: "everyone" }), " Shared with the knowledge base"),
  );
  const name = el("input", { type: "text", id: "kb-name", placeholder: "New knowledge base name" });
  const chosen = () => document.querySelector("input[name=visibility]:checked")?.value ?? "private";
  return el("li", {}, "Knowledge base",
    el("div", {}, pick, button("Use this one", async () => {
      await send({ type: "chooseKnowledgeBase", knowledgeBase: pick.value, visibility: chosen() });
      render("Knowledge base chosen.");
    })),
    el("div", {}, name, button("Create and use", async () => {
      await send({ type: "chooseKnowledgeBase", create: true, name: name.value.trim(), visibility: chosen() });
      render("Knowledge base created.");
    })),
    visible,
    el("button", { type: "button", id: "load-kbs", onclick: () => loadKnowledgeBases(pick) }, "List knowledge bases"),
  );
}

async function loadKnowledgeBases(pick) {
  const { knowledgeBases } = await send({ type: "knowledgeBases" });
  pick.replaceChildren(...knowledgeBases.map((entry) => el("option", { value: entry.id }, entry.name)));
}

async function jobsLine() {
  const { jobs } = await send({ type: "browserJobs" });
  const summary = jobsSummary(jobs);
  if (!summary.open.length) return;
  document.getElementById("jobs-line")?.replaceChildren(
    `${summary.text}. `,
    button("Review", () => api.tabs.create({ url: api.runtime.getURL("popup.html?jobs=1") }), { id: "jobs-open" }),
  );
}

async function readJobs(jobs) {
  if (!(await api.permissions.request({ origins: [...new Set(jobs.map((job) => originPattern(job.site)))] }))) {
    await renderJobs("Nothing was read: the browser was not given access.");
    return;
  }
  app.querySelectorAll("button").forEach((node) => {
    node.disabled = true;
  });
  app.append(notice("Reading. Keep this tab open."));
  const { results } = await send({ type: "rescueAll", jobs });
  await renderJobs(rescueText(results));
}

async function renderJobs(note) {
  let jobs;
  try {
    ({ jobs } = await send({ type: "browserJobs" }));
  } catch (error) {
    app.replaceChildren(notice(error.message));
    return;
  }
  const summary = jobsSummary(jobs);
  const act = (list) => async () => {
    try {
      await readJobs(list);
    } catch (error) {
      await renderJobs(error.message);
    }
  };
  app.replaceChildren(...[
    el("h1", { text: summary.open.length ? summary.text : "No pages are waiting" }),
    note ? notice(note) : null,
    summary.open.length
      ? el("p", { class: "muted" }, "Your browser opens them with your own sign-ins and sends only the page text. Cookies stay here.")
      : null,
    summary.open.length > 1
      ? button(`Read all ${summary.open.length} sites`, act(summary.open), { id: "read-all" })
      : null,
    el("ul", { id: "jobs" }, summary.open.map((job) => {
      const words = prompt(job);
      return el("li", { class: "job" },
        el("strong", {}, words.title),
        el("p", { class: "muted" }, words.body),
        button("Read with my browser", act([job])));
    })),
  ].filter(Boolean));
}

function renderMain(state, tab, status, note) {
  const privacy = el("input", {
    type: "checkbox",
    id: "private",
    checked: state.private === true,
    onchange: (event) => send({ type: "settings", patch: { private: event.target.checked ? true : null } }),
  });
  const comment = el("textarea", { id: "note", rows: 3, placeholder: "A note for this page" });
  const marks = (status.highlights ?? []).map((mark) =>
    el("li", { class: "highlight" }, el("q", {}, mark.exact), mark.note ? el("p", {}, mark.note) : null),
  );
  const toast = status.toast && status.toast.captureId ? toastFor(status.toast, tab) : null;
  const askButton = status.captureId
    ? button("Ask now", () => send({ type: "askNow", captureId: status.captureId }), { id: "ask" })
    : null;
  const lines = [
    el("header", {},
      el("h1", { text: status.title || tab.title || "This page" }),
      el("p", { class: "muted" }, `Saved to ${state.knowledgeBaseName || state.knowledgeBase}`,
        " ", button("Change", () => renderSetup({ ...state, knowledgeBase: "" }))),
    ),
    el("label", {}, privacy, " Private to me"),
    comment,
    el("div", { class: "actions" },
      button("Save with highlight (Ctrl+Shift+S)", async () => {
        try {
          const outcome = await send({ type: "save", tabId: tab.id, note: comment.value });
          render(outcome.queued ? "Offline. It will be sent when the region answers." : "Saved.");
        } catch (error) {
          render(error.message);
        }
      }, { id: "save" }),
      button(status.starred ? "Starred" : "Star (Alt+Shift+F)", async () => {
        try {
          const outcome = await send({ type: "star", tabId: tab.id });
          render(outcome.queued ? "Offline. It will be sent when the region answers." : "Starred.");
        } catch (error) {
          render(error.message);
        }
      }, { id: "star" }),
      askButton,
    ),
    el("p", { class: "status", id: "status" },
      status.starred ? "★ Saved in your knowledge base." : "Not saved yet."),
    el("p", { class: "muted", id: "collection" }, collectionText(status.trail ?? "off")),
    el("div", { class: "actions" },
      button(status.trail === "paused" ? "Resume collection" : "Pause collection", async () => {
        try {
          await send({ type: "pause", paused: status.trail !== "paused" });
          render(status.trail === "paused" ? "Collection resumed." : "Collection paused.");
        } catch (error) {
          render(error.message);
        }
      }, { id: "pause" }),
      button("Not work", async () => {
        try {
          const outcome = await send({ type: "notWork", tabId: tab.id });
          render(outcome.ok ? "Marked as not work." : "This page is not in your trail.");
        } catch (error) {
          render(error.message);
        }
      }, { id: "not-work" }),
    ),
    toast,
    marks.length ? el("section", {}, el("h2", {}, "Your highlights on this page"), el("ul", { id: "highlights" }, marks)) : null,
    spoolLine(state),
    el("p", { id: "jobs-line" }),
    note ? notice(note) : null,
  ];
  app.replaceChildren(...lines.filter(Boolean));
  jobsLine().catch(() => undefined);
}

function toastFor(last, tab) {
  return el("div", { class: "toast", role: "status", id: "toast" },
    last.queued ? "Waiting to send. " : `Saved to ${last.knowledgeBase}. `,
    button("Undo", async () => {
      await send({ type: "undo", captureId: last.captureId });
      render("Removed.");
    }, { id: "undo" }),
    button("Change KB", async () => {
      const { knowledgeBases } = await send({ type: "knowledgeBases" });
      const pick = el("select", { id: "change-kb" }, knowledgeBases.map((entry) => el("option", { value: entry.id }, entry.name)));
      const apply = button("Move", async () => {
        await send({ type: "changeKb", tabId: tab.id, captureId: last.captureId, knowledgeBase: pick.value });
        render("Moved.");
      });
      app.querySelector(".toast")?.append(pick, apply);
    }, { id: "change-kb-open" }),
  );
}

async function render(note) {
  let state;
  try {
    state = await send({ type: "state" });
  } catch (error) {
    app.replaceChildren(notice(error.message));
    return;
  }
  if (!state.signedIn || !state.regionUrl || !state.knowledgeBase) {
    renderSetup(state, note);
    return;
  }
  const tab = await activeTab();
  let status;
  try {
    status = await send({ type: "status", tabId: tab.id });
  } catch (error) {
    renderMain(state, tab, { highlights: [] }, error.message);
    return;
  }
  renderMain(state, tab, status, note);
}

if (params.has("jobs")) {
  renderJobs("");
} else if (params.has("setup")) {
  send({ type: "state" }).then((state) => renderSetup(state, ""));
} else {
  render("");
}
