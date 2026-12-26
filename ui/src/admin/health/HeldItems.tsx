import { useMutation } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { Upkeep, UpkeepHeldItem } from "../../api/types";
import { Button } from "../../components/form";
import { usePermissions } from "../../state/permissions";
import { gigabytes, leaves } from "./model";

export function HeldItems({ upkeep, onBack, onChanged }: { upkeep: Upkeep | undefined; onBack: () => void; onChanged: () => void }) {
  const held = upkeep?.held ?? [];
  const restored = upkeep?.restored ?? [];
  return (
    <section className="hl" aria-label="Held items">
      <header className="hl-head">
        <h3 className="hl-title">Held items</h3>
        <Button size="small" variant="ghost" onClick={onBack}>Back to Health</Button>
      </header>
      <p>{!upkeep ? "Loading…" : held.length ? "You can restore these." : "Nothing is held right now."}</p>
      <ul className="hl-needs">
        {held.map((item) => <HeldCard key={item.id} item={item} canRemove={upkeep?.can_apply ?? false} onChanged={onChanged} />)}
      </ul>
      {restored.length ? (
        <section className="hl-section">
          <h4 className="hl-subtitle">Restored today</h4>
          <ul className="hl-rows">
            {restored.map((item) => <li key={item.id} className="hl-row"><span className="hl-row__name">{item.label}</span><span className="hl-row__value">{gigabytes(item.bytes)}</span></li>)}
          </ul>
        </section>
      ) : null}
    </section>
  );
}

function HeldCard({ item, canRemove, onChanged }: { item: UpkeepHeldItem; canRemove: boolean; onChanged: () => void }) {
  const { can } = usePermissions();
  const act = useMutation({
    mutationFn: (action: "restore" | "remove") => (action === "restore" ? api.restoreHeld(item.id) : api.removeHeld(item.id)),
    onSuccess: onChanged,
  });
  return (
    <li className="hl-need">
      <strong className="hl-need__title">{item.label}</strong>
      <span className="hl-need__detail">{[gigabytes(item.bytes), item.reason, leaves(item.remove_after)].filter(Boolean).join(" · ")}</span>
      <div className="hl-need__actions">
        {can("sources.manage") ? <Button size="small" variant="primary" disabled={act.isPending} onClick={() => act.mutate("restore")} aria-label={`Restore ${item.label}`}>Restore</Button> : null}
        {canRemove ? <Button size="small" variant="danger" disabled={act.isPending} onClick={() => act.mutate("remove")} aria-label={`Remove ${item.label} now`}>Remove now</Button> : null}
      </div>
      {act.error ? <span className="error small" role="alert">{act.error.message}</span> : null}
    </li>
  );
}
