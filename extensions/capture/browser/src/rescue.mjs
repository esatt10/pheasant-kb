export const MAX_IN_FLIGHT = 4;
export const MAX_BACKGROUND_TABS = 1;
export const RENDER_WAIT_MS = 8000;

const SHELL_TEXT = 200;
const SCRIPT_ASK = /(?:enable|turn on)\s+javascript|javascript\s+(?:is\s+)?required|requires?\s+javascript/i;

export function originPattern(url) {
  const parsed = new URL(url);
  return `${parsed.protocol}//${parsed.host}/*`;
}

export function sameSite(a, b) {
  const left = new URL(a);
  const right = new URL(b);
  return left.protocol === right.protocol && left.host === right.host;
}

export function prompt(job) {
  const readers = job.readers === "private" ? "only you" : `everyone who can read ${job.knowledge_base}`;
  const first = job.private_until_checked ? " Pages stay private to you until you check them." : "";
  return {
    title: `${job.pages} pages of ${new URL(job.site).host} need your browser`,
    body: `Read with your browser into ${job.knowledge_base}; ${readers} can read them.${first}`,
    actions: [
      { id: "read", label: "Read with my browser" },
      { id: "export", label: "Export a file instead" },
    ],
    everySync: { label: "Do this on every scheduled sync", value: Boolean(job.every_sync) },
  };
}

export function badgeForJobs(jobs) {
  const open = (jobs || []).filter((job) => job.status === "open").length;
  return open ? String(open) : "";
}

export function jobsSummary(jobs) {
  const open = (jobs || []).filter((job) => job.status === "open");
  const pages = open.reduce((total, job) => total + job.pages, 0);
  return {
    open,
    pages,
    text: `${pages} ${pages === 1 ? "page" : "pages"} on ${open.length} ${open.length === 1 ? "site" : "sites"} could not be read by your region`,
  };
}

export function rescueText(results) {
  const read = results.reduce((total, one) => total + (one.outcome === "sent" ? one.result?.stored?.length ?? 0 : 0), 0);
  const failed = results.filter((one) => one.outcome !== "sent").length;
  const partial = results.reduce((total, one) => total + (one.failed?.length ?? 0), 0);
  const parts = [`Read ${read} ${read === 1 ? "page" : "pages"}.`];
  if (partial) parts.push(`${partial} did not open in your browser either.`);
  if (failed) parts.push(`${failed} ${failed === 1 ? "site" : "sites"} sent nothing.`);
  return parts.join(" ");
}

export async function requestSiteAccess(permissions, site) {
  const wanted = { origins: [originPattern(site)] };
  if (await permissions.contains?.(wanted)) return true;
  return permissions.request(wanted);
}

export async function releaseSiteAccess(permissions, site) {
  try {
    return await permissions.remove({ origins: [originPattern(site)] });
  } catch {
    return false;
  }
}

export function looksLikeShell(html) {
  const visible = String(html || "")
    .replace(/<(head|script|style|noscript|template|svg)\b[\s\S]*?<\/\1\s*>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return visible.length < SHELL_TEXT || SCRIPT_ASK.test(visible);
}

export async function fetchPage(url, site, fetchImpl = globalThis.fetch) {
  if (!sameSite(url, site)) throw new Error(`not a page of ${site}: ${url}`);
  const response = await fetchImpl(url, { method: "GET", credentials: "include", redirect: "follow" });
  if (response.url && !sameSite(response.url, site)) {
    throw new Error(`redirected off ${site}`);
  }
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return { url, html: await response.text() };
}

export function tabQueue(render) {
  let chain = Promise.resolve();
  let open = 0;
  return {
    get open() {
      return open;
    },
    render(url) {
      const next = chain.then(async () => {
        open += 1;
        try {
          return await render(url);
        } finally {
          open -= 1;
        }
      });
      chain = next.catch(() => undefined);
      return next;
    },
  };
}

export async function pool(values, limit, work) {
  const results = new Array(values.length);
  let next = 0;
  let inFlight = 0;
  let peak = 0;
  async function worker() {
    while (next < values.length) {
      const index = next;
      next += 1;
      inFlight += 1;
      peak = Math.max(peak, inFlight);
      try {
        results[index] = await work(values[index]);
      } catch (error) {
        results[index] = { url: values[index], error: error?.message || String(error) };
      } finally {
        inFlight -= 1;
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, values.length) }, worker));
  return { results, peak };
}

export async function readJob({ ticket, fetchImpl, render }) {
  const tabs = tabQueue(render);
  const { results, peak } = await pool(ticket.urls, MAX_IN_FLIGHT, async (url) => {
    const page = await fetchPage(url, ticket.site, fetchImpl);
    if (!looksLikeShell(page.html) || !render) return page;
    return { url, html: await tabs.render(url) };
  });
  return {
    items: results.filter((r) => r && !r.error),
    failed: results.filter((r) => r && r.error),
    peak,
  };
}

export async function runJob({ call, permissions, job, fetchImpl, render }) {
  const granted = await requestSiteAccess(permissions, job.site);
  if (!granted) return { outcome: "declined" };
  try {
    const issued = await call({ method: "POST", path: `browser-jobs/${job.job_id}/token` });
    if (!issued.ok) return { outcome: "refused", status: issued.status };
    const ticket = issued.data;
    const read = await readJob({ ticket, fetchImpl, render });
    if (!read.items.length) return { outcome: "nothing", failed: read.failed };
    const sent = await call({
      method: "POST",
      path: `browser-jobs/${job.job_id}/items`,
      body: { token: ticket.token, items: read.items },
    });
    return { outcome: sent.ok ? "sent" : "refused", result: sent.data, failed: read.failed };
  } finally {
    await releaseSiteAccess(permissions, job.site);
  }
}

const CRC = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(bytes) {
  let c = 0xffffffff;
  for (const byte of bytes) c = CRC[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function u16(n) {
  return [n & 0xff, (n >>> 8) & 0xff];
}

function u32(n) {
  return [n & 0xff, (n >>> 8) & 0xff, (n >>> 16) & 0xff, (n >>> 24) & 0xff];
}

export function storedZip(files) {
  const encoder = new TextEncoder();
  const parts = [];
  const central = [];
  let offset = 0;
  for (const file of files) {
    const name = encoder.encode(file.name);
    const data = typeof file.data === "string" ? encoder.encode(file.data) : file.data;
    const crc = crc32(data);
    const header = [
      ...u32(0x04034b50), ...u16(20), ...u16(0x0800), ...u16(0), ...u16(0), ...u16(0),
      ...u32(crc), ...u32(data.length), ...u32(data.length), ...u16(name.length), ...u16(0),
    ];
    parts.push(Uint8Array.from(header), name, data);
    central.push([
      ...u32(0x02014b50), ...u16(20), ...u16(20), ...u16(0x0800), ...u16(0), ...u16(0), ...u16(0),
      ...u32(crc), ...u32(data.length), ...u32(data.length), ...u16(name.length), ...u16(0),
      ...u16(0), ...u16(0), ...u16(0), ...u32(0), ...u32(offset),
    ], name);
    offset += header.length + name.length + data.length;
  }
  let size = 0;
  const centralParts = [];
  for (let i = 0; i < central.length; i += 2) {
    const head = Uint8Array.from(central[i]);
    centralParts.push(head, central[i + 1]);
    size += head.length + central[i + 1].length;
  }
  const end = Uint8Array.from([
    ...u32(0x06054b50), ...u16(0), ...u16(0), ...u16(files.length), ...u16(files.length),
    ...u32(size), ...u32(offset), ...u16(0),
  ]);
  const all = [...parts, ...centralParts, end];
  const out = new Uint8Array(all.reduce((n, part) => n + part.length, 0));
  let at = 0;
  for (const part of all) {
    out.set(part, at);
    at += part.length;
  }
  return out;
}

export function exportArchive(pages) {
  const files = [];
  const manifest = [];
  pages.forEach((page, index) => {
    const markdown = `pages/${index}.md`;
    files.push({ name: markdown, data: page.markdown ?? page.text ?? "" });
    const entry = { file: markdown, url: page.url, title: page.title || "" };
    if (page.snapshot) {
      entry.snapshot = `snapshots/${index}.mhtml`;
      files.push({ name: entry.snapshot, data: page.snapshot });
    }
    manifest.push(entry);
  });
  files.push({ name: "manifest.json", data: JSON.stringify({ pages: manifest }) });
  return storedZip(files);
}

export async function snapshotTab(pageCapture, tabId) {
  if (!pageCapture?.saveAsMHTML) return null;
  const blob = await pageCapture.saveAsMHTML({ tabId });
  return new Uint8Array(await blob.arrayBuffer());
}
