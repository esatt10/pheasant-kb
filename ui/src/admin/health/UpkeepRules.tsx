import type { Upkeep } from "../../api/types";
import { Button } from "../../components/form";
import { gigabytes } from "./model";

const KINDS: Record<string, string> = {
  person: "Only you remove these",
  protected: "Never removed",
  held: "Held first",
  working: "Goes by itself",
  derived: "Follows its document",
};

const ACTIONS: Record<string, string> = {
  cleared: "Cleared",
  held: "Set aside",
  restored: "Restored",
  removed: "Removed",
  repaired: "Repaired",
  requeued: "Asked again",
  restarted: "Restarted",
};

export function UpkeepRules({ upkeep, onBack }: { upkeep: Upkeep | undefined; onBack: () => void }) {
  const owners = new Map<string, Set<string>>();
  for (const kept of upkeep?.kept ?? []) {
    const kind = KINDS[kept.kind] ?? kept.kind;
    owners.set(kind, (owners.get(kind) ?? new Set()).add(`${kept.owner}: ${kept.rule}`));
  }
  return (
    <section className="hl" aria-label="Rules">
      <header className="hl-head">
        <h3 className="hl-title">Rules</h3>
        <Button size="small" variant="ghost" onClick={onBack}>Back to Health</Button>
      </header>
      <ul className="hl-rows">
        {(upkeep?.rules ?? []).map((rule) => (
          <li key={rule.id} className="hl-row">
            <span className="hl-row__name">{rule.label}</span>
            <span className="hl-row__value">{rule.action}</span>
            <span className="hl-row__note muted small">{rule.when}</span>
          </li>
        ))}
      </ul>
      {[...owners].map(([kind, rules]) => (
        <details key={kind} className="hl-section">
          <summary>{kind}</summary>
          <ul className="small">{[...rules].map((rule) => <li key={rule}>{rule}</li>)}</ul>
        </details>
      ))}
      <section className="hl-section">
        <h4 className="hl-subtitle">What it did</h4>
        <ul className="hl-rows">
          {(upkeep?.receipts ?? []).slice(0, 30).map((receipt) => (
            <li key={receipt.id} className="hl-row">
              <span className="hl-row__name">{ACTIONS[receipt.action] ?? receipt.action}: {receipt.label ?? receipt.rule}</span>
              <span className="hl-row__value">{receipt.bytes ? gigabytes(receipt.bytes) : receipt.count}</span>
              <span className="hl-row__note muted small">{new Date(receipt.at).toLocaleString()} · {receipt.actor === "upkeep" ? "by itself" : receipt.actor} · {receipt.reason}</span>
            </li>
          ))}
        </ul>
        {upkeep && !upkeep.receipts.length ? <p className="muted small">Nothing yet.</p> : null}
      </section>
    </section>
  );
}
