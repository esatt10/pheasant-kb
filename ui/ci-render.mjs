/**
 * Render the tuning page against a real region and fail on any console error.
 *
 * Typechecking proves the page compiles against the API's shapes. It does not
 * prove the page *renders*: `api/types.ts` is hand-written, so a field that is
 * actually nullable and typed as a number produces a type-clean build and a
 * blank panel in a browser. A chart dividing by zero on an empty sweep is the
 * same class of thing.
 *
 * So this boots the real server over a real region, opens the page, and treats
 * a console error as a failure. It also asserts the sections that must exist
 * are present — a page that renders nothing renders without errors too.
 *
 * The same region then serves the Notebook at phone width, which a desktop
 * viewport never exercises (see below).
 */
import { spawn } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const work = mkdtempSync(join(tmpdir(), 'pheasant-ci-'));

function run(cmd, args, opts = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { cwd: ROOT, stdio: 'inherit', ...opts });
    child.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`${cmd} exited ${code}`))));
  });
}

// A region with indexed content, recorded proof, sampled traffic and one
// completed batch — everything the page has a panel for.
//
// The seeding lives in `scripts/seed_render_region.py`, not in a template
// literal here. Escaping a Python program through JavaScript is a minefield
// (the first attempt died on an unterminated string that was invisible in
// either file alone), and a Python program inside a `.mjs` is one nothing
// lints or formats.
// One port, stated once and passed to both sides. It used to be written into
// the config as `server.api.port` — which is not a field, so it was dropped
// and the region served on the default while this polled that default by
// accident.
const PORT = 8799;

await run('python', [
  join(ROOT, 'scripts', 'seed_render_region.py'),
  '--work', work,
  '--port', String(PORT),
]);

const server = spawn('python', ['-m', 'pheasant', 'serve', '--config', join(work, 'pheasant.yaml')], {
  cwd: ROOT,
  stdio: 'inherit',
});
process.on('exit', () => server.kill());

const base = `http://127.0.0.1:${PORT}`;
for (let i = 0; i < 60; i += 1) {
  try {
    const r = await fetch(`${base}/health`);
    if (r.ok) break;
  } catch { /* not up yet */ }
  await new Promise((r) => setTimeout(r, 1000));
}

const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM || undefined });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const errors = [];
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
page.on('pageerror', (e) => errors.push(String(e)));

// The app keeps its Activity stream open for as long as a page is up, so the
// network is never idle: wait for the page itself instead.
const open = async (target, path, settleMs = 800) => {
  await target.goto(`${base}${path}`, { waitUntil: 'load' });
  await target.waitForSelector('.shell__content', { timeout: 20000 });
  await target.waitForTimeout(settleMs);
};

await open(page, '/tuning');
await page.getByText('Retrieval tuning').first().waitFor({ timeout: 20000 }).catch(() => {});
await page.waitForTimeout(3000);

const body = await page.textContent('body');
const required = [
  'Retrieval tuning',
  'Live pipeline health',
  'What this region ranks with',
  'Where retrieval loses documents',
];
const missing = required.filter((text) => !body.includes(text));

// A sweep chart must actually have drawn geometry — an empty <svg> passes a
// text assertion and tells a reader nothing.
const marks = await page.locator('.sweep svg circle').count();

// The Notebook at phone width. Below 860px its layout leaves the graph tile
// out of every column, and the graph used to render anyway, into a detached
// host: Cytoscape measured NaN, threw, and React unmounted the whole app, so
// a phone saw an empty page. A blank page logs the error once and then has
// nothing to assert on, so this checks for the composer as well.
const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true });
const phoneErrors = [];
phone.on('pageerror', (e) => phoneErrors.push(String(e)));
await open(phone, '/', 3000);
const composer = await phone.locator('textarea').count();

// Every page must lay out at the phone's own width. One element wider than
// the screen (the topbar's nav and buttons, once) makes a mobile browser
// lay the whole app out at that width and zoom out to fit it, so everything
// is unreadably small and nothing fails or logs.
const tooWide = [];
for (const route of ['/', '/sources', '/graph', '/artifacts', '/activity', '/memory', '/evaluation', '/tuning', '/config']) {
  await open(phone, route);
  const width = await phone.evaluate(() => document.documentElement.scrollWidth);
  if (width > 390) tooWide.push(`${route} laid out ${width}px wide`);
}

// The same six places, in the same order, on a phone, a tablet and a
// desktop (UI-1). On a phone they sit in a bar along the bottom edge; the
// rest of the app is one tap away under More.
const PLACES = ['Ask', 'Sources', 'Graph', 'Knowledge Builder', 'Artifacts', 'Activity'];
const navFailures = [];
const primaryLabels = (target) =>
  target.locator('nav[aria-label="Main"] .appnav__primary > li:not(.appnav__more-item) .appnav__label').allTextContents();
for (const [width, height] of [[390, 844], [820, 1180], [1440, 1000]]) {
  const target = width === 390 ? phone : await browser.newPage({ viewport: { width, height } });
  await open(target, '/');
  const labels = (await primaryLabels(target)).map((label) => label.trim());
  if (labels.join('|') !== PLACES.join('|')) navFailures.push(`${width}px: ${labels.join(', ') || 'no places'}`);
  // Under 1240px More is a button; at desktop width its places sit inline.
  const moreButton = target.getByRole('button', { name: /^More/ });
  if (await moreButton.isVisible()) {
    await moreButton.click();
    if ((await moreButton.getAttribute('aria-expanded')) !== 'true') navFailures.push(`${width}px: More did not open`);
  }
  const more = await target.locator('#appnav-more a:visible').count();
  if (more === 0) navFailures.push(`${width}px: no places under More`);
  await target.keyboard.press('Escape');
  if (width === 390) {
    const box = await target.locator('nav[aria-label="Main"]').boundingBox();
    if (!box || box.y + box.height < 844 - 2) navFailures.push('390px: the nav is not along the bottom edge');
  }
  if (target !== phone) await target.close();
}

// Everything a finger or pointer presses is at least 24px each way (RE-4,
// WCAG 2.2 target size). axe-core would check this too, but it is MPL-2.0,
// so the check is written here instead. Links (and buttons drawn as links)
// inside running text are exempt, as WCAG exempts them.
const smallTargets = [];
for (const route of ['/', '/sources', '/activity']) {
  await open(phone, route);
  const found = await phone.evaluate(() => {
    const out = [];
    for (const el of document.querySelectorAll('button, a[href], [role="tab"], [role="menuitem"], input:not([type="hidden"]), select')) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      // WCAG's inline exception: a link, or a button drawn as one, inside a
      // sentence takes the sentence's line height.
      const inline = el.tagName === 'A' || el.classList.contains('link-button');
      if (inline && el.closest('p, li.prose, .markdown')) continue;
      if (r.width < 24 || r.height < 24) out.push(`${el.tagName.toLowerCase()} "${(el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 30)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
    return out;
  });
  for (const entry of found) smallTargets.push(`${route}: ${entry}`);
}

// The Notebook shows one tile at a time on a phone: Chat or Sources (UI-2).
// Graph and Artifacts are places of their own there. Each tab has to render
// its tile into a host that is in the page and still fit the width.
await open(phone, '/');
const tabs = ['Chat', 'Sources'];
const tabFailures = [];
const tabNames = (await phone.getByRole('tab').allTextContents()).map((name) => name.trim());
if (tabNames.some((name) => !tabs.some((tab) => name.startsWith(tab)))) tabFailures.push(`extra tabs: ${tabNames.join(', ')}`);
for (const name of tabs) {
  await phone.getByRole('tab', { name: new RegExp(`^${name}`) }).click();
  await phone.waitForTimeout(1200);
  // One open tile, with something in it (the panel nests its open tab's host
  // inside its own, so hosts are not the thing to count).
  const shown = await phone.locator('.tile-col--center > .tile--open').count();
  const filled = await phone.locator('.tile-col--center > .tile--open .pane').count();
  const width = await phone.evaluate(() => document.documentElement.scrollWidth);
  if (shown !== 1 || filled === 0 || width > 390) tabFailures.push(`${name}: ${shown} tiles shown, ${filled} panes, ${width}px wide`);
}

// A keyboard command starts a real sync and Activity receives its outcome.
await open(page, '/');
const draft = page.locator('.composer textarea');
const palette = page.getByRole('dialog', { name: 'Command bar' });
const command = palette.getByRole('combobox');
await draft.focus();
await page.keyboard.press('Control+k');
await command.waitFor();
await command.press('Escape');
if (!await draft.evaluate((element) => element === document.activeElement)) {
  throw new Error('The command bar did not restore focus to the composer');
}
await page.keyboard.press('Control+k');
await command.fill('Sync docs');
await palette.getByRole('option', { name: /^Sync docs\b/ }).waitFor();
await command.press('Enter');
await page.getByRole('navigation', { name: 'Main', exact: true }).getByRole('link', { name: 'Activity' }).click();
const finishedSync = page.getByRole('region', { name: 'Finished' }).getByRole('listitem').filter({ hasText: 'Indexing docs' });
await finishedSync.getByText('succeeded', { exact: true }).waitFor({ timeout: 45000 });
await open(page, '/syncs');
await page.waitForURL('**/activity?view=history');

await browser.close();
server.kill();

if (phoneErrors.length || composer === 0) {
  console.error('the Notebook did not render at phone width:', phoneErrors);
  process.exit(1);
}
if (tooWide.length) {
  console.error('pages wider than a 390px phone (the browser zooms them out):', tooWide);
  process.exit(1);
}
if (tabFailures.length) {
  console.error('the Notebook tabs at phone width:', tabFailures, phoneErrors);
  process.exit(1);
}
if (navFailures.length) {
  console.error('the main places differ between phone, tablet and desktop:', navFailures);
  process.exit(1);
}
if (smallTargets.length) {
  console.error('press targets under 24px at phone width:', smallTargets);
  process.exit(1);
}

if (errors.length) {
  console.error('console errors:', errors);
  process.exit(1);
}
if (missing.length) {
  console.error('sections missing from the rendered page:', missing);
  process.exit(1);
}
if (marks === 0) {
  console.error('no sweep marks were drawn; the charts rendered empty');
  process.exit(1);
}
console.log(`tuning page rendered clean: ${marks} sweep marks, no console errors; every page fits a phone; the six places match at 390, 820 and 1440px`);
