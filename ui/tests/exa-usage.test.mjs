import test from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const exa = await load("admin/exaUsage.ts");

const status = (over) => ({ connected: true, connection: "exa", spent_dollars: 1.234, cap_dollars: null, over_cap: false, ...over });

test("dollars rounds to cents and reports unknown for null", () => {
  assert.equal(exa.dollars(1.005), "$1.00");
  assert.equal(exa.dollars(2.5), "$2.50");
  assert.equal(exa.dollars(0), "$0.00");
  assert.equal(exa.dollars(0.0042), "$0.0042");
  assert.equal(exa.dollars(null), "unknown");
  assert.equal(exa.dollars(undefined), "unknown");
});

test("provider choices round trip", () => {
  for (const choice of ["searxng", "exa_first", "searxng_first", "exa"]) {
    assert.equal(exa.providerChoice(exa.providersFor(choice)), choice);
  }
  assert.equal(exa.providerChoice([]), "searxng");
  assert.deepEqual(exa.providersFor("exa_first"), ["exa", "searxng"]);
});

test("capLine covers no cap, under cap and over cap", () => {
  assert.match(exa.capLine(status({})), /\$1\.23 spent on Exa this month, no cap/);
  assert.match(exa.capLine(status({ cap_dollars: 5 })), /\$1\.23 spent on Exa this month of the \$5\.00 cap/);
  assert.match(exa.capLine(status({ cap_dollars: 1, over_cap: true })), /over the \$1\.00 cap/);
  assert.match(exa.capLine(undefined), /not available/);
});

test("callOutcome tones", () => {
  assert.deepEqual(exa.callOutcome({ outcome: "ok" }), { label: "ok", tone: "ok" });
  assert.equal(exa.callOutcome({ outcome: "capped" }).tone, "warn");
  assert.deepEqual(exa.callOutcome({ outcome: "out_of_budget" }), { label: "out of budget", tone: "error" });
});

test("missingProviderNote names the missing provider", () => {
  const base = { key: "PHEASANT_SEARXNG_URL", connected: true };
  const noSearx = exa.missingProviderNote({ ...base, providers: ["exa", "searxng"], searxng: false, exa: status({}) });
  assert.match(noSearx, /SearXNG is not set/);
  assert.match(noSearx, /PHEASANT_SEARXNG_URL/);
  const neither = exa.missingProviderNote({ ...base, connected: false, providers: ["searxng"], exa: status({ connected: false }) });
  assert.match(neither, /No web search service/);
  assert.match(neither, /Sources > Connections/);
  const noExa = exa.missingProviderNote({ ...base, providers: ["exa", "searxng"], searxng: true, exa: status({ connected: false }) });
  assert.match(noExa, /Exa is not connected/);
  assert.equal(exa.missingProviderNote({ ...base, providers: ["exa", "searxng"], searxng: true, exa: status({}) }), null);
  assert.equal(exa.missingProviderNote({ ...base, providers: ["searxng"], exa: status({ connected: false }) }), null);
});
