import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { HealthNeed, RegionStatus } from "../../api/types";
import { Button } from "../../components/form";
import { useRegionStatus } from "../../hooks/useRegion";
import { usePermissions } from "../../state/permissions";
import { HeldItems } from "./HeldItems";
import { NeedCard } from "./NeedCard";
import { TidyPreview } from "./TidyPreview";
import { UpkeepRules } from "./UpkeepRules";
import { diskSentence, gigabytes, leaves } from "./model";
import "./health.css";

type View = "health" | "preview" | "held" | "rules";

export function HealthPanel() {
  const [view, setView] = useState<View>("health");
  const { can } = usePermissions();
  const region = useRegionStatus();
  const upkeep = useQuery({ queryKey: ["upkeep"], queryFn: api.upkeep, refetchInterval: 30_000, retry: false });
  const status = region.data;
  if (region.isLoading) return <p className="muted small">Checking…</p>;
  if (!status) return <p className="error small" role="alert">Pheasant isn&apos;t answering. It checks again by itself.</p>;
  const back = () => setView("health");
  if (view === "preview") return <TidyPreview onClose={back} onDone={() => { void region.refetch(); void upkeep.refetch(); }} />;
  if (view === "held") return <HeldItems upkeep={upkeep.data} onBack={back} onChanged={() => { void upkeep.refetch(); void region.refetch(); }} />;
  if (view === "rules") return <UpkeepRules upkeep={upkeep.data} onBack={back} />;
  const heldCount = upkeep.data?.held.length ?? 0;
  return (
    <section className="hl" aria-label="Health">
      <p className={`hl-headline hl-headline--${status.health ?? "healthy"}`} role="status">{status.health_message ?? status.message}</p>
      {upkeep.data?.preview_until ? (
        <p className="hl-note small">
          This installation is new to Upkeep, so nothing is removed or set aside by itself until{" "}
          {new Date(upkeep.data.preview_until).toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}.
          You can preview a tidy and start it yourself before then.
        </p>
      ) : null}
      <Needs needs={status.needs ?? []} status={status} onReview={() => setView("preview")} />
      <Room status={status} />
      <SelfRepair status={status} />
      <Keeps status={status} />
      <div className="hl-actions">
        {upkeep.data?.can_apply ? <Button variant="primary" onClick={() => setView("preview")}>Preview a tidy</Button> : null}
        {can("knowledge.use") ? <Button onClick={() => setView("held")}>Open held items{heldCount ? ` (${heldCount})` : ""}</Button> : null}
        {upkeep.data?.rules.length ? <Button variant="ghost" onClick={() => setView("rules")}>Rules</Button> : null}
      </div>
    </section>
  );
}

function Needs({ needs, status, onReview }: { needs: HealthNeed[]; status: RegionStatus; onReview: () => void }) {
  if (!needs.length) return null;
  return (
    <ul className="hl-needs" aria-label="Needs you">
      {needs.map((need) => <NeedCard key={need.id} need={need} limits={status.memory_limits ?? null} onReview={onReview} />)}
    </ul>
  );
}

function Meter({ label, value, percent, note, tone }: { label: string; value: string; percent: number | null; note?: string | null; tone?: string }) {
  return (
    <li className="hl-meter">
      <span className="hl-meter__label">{label}</span>
      <span className="hl-meter__value">{value}</span>
      {percent != null ? (
        <span className="hl-meter__bar" role="img" aria-label={`${label}: ${Math.round(percent)}% used`}>
          <span className={`hl-meter__fill${tone ? ` hl-meter__fill--${tone}` : ""}`} style={{ width: `${Math.min(100, Math.max(1, percent))}%` }} />
        </span>
      ) : null}
      {note ? <span className="hl-meter__note muted small">{note}</span> : null}
    </li>
  );
}

function Room({ status }: { status: RegionStatus }) {
  const memory = status.memory;
  if (!memory && !status.disks?.length) return null;
  const used = memory?.machine_used_bytes ?? memory?.used_bytes;
  const total = memory?.machine_bytes ?? memory?.limit_bytes;
  return (
    <section className="hl-section">
      <h3 className="hl-title">Room on this machine</h3>
      <ul className="hl-meters">
        {used != null && total ? (
          <Meter
            label="Memory" value={`${gigabytes(used)} of ${gigabytes(total)}`} percent={(100 * used) / total}
            tone={memory?.easing ? "warn" : undefined}
            note={memory?.easing ? `Short of memory, so Pheasant is ${memory.easing_detail}.` : null}
          />
        ) : null}
        {(status.disks ?? []).map((disk) => (
          <Meter
            key={disk.kind} label={disk.label} value={`${gigabytes(disk.free_bytes)} free`} percent={disk.percent}
            tone={disk.level === "refuse" ? "bad" : disk.level === "ok" ? undefined : "warn"} note={diskSentence(disk)}
          />
        ))}
      </ul>
    </section>
  );
}

function SelfRepair({ status }: { status: RegionStatus }) {
  if (!status.repairs) return null;
  return (
    <section className="hl-section">
      <h3 className="hl-title">Self-repair, last 7 days</h3>
      {status.repairs.length ? (
        <ul className="hl-rows">
          {status.repairs.map((repair) => (
            <li key={repair.kind} className="hl-row">
              <span className="hl-row__name">{repair.label}</span>
              <span className="hl-row__value">{repair.count.toLocaleString()}</span>
              <span className="hl-row__note muted small">{repair.detail}{repair.last_at ? ` · ${new Date(repair.last_at).toLocaleString(undefined, { weekday: "long", hour: "numeric", minute: "2-digit" })}` : ""}</span>
            </li>
          ))}
        </ul>
      ) : <p className="muted small">Nothing needed repair.</p>}
    </section>
  );
}

function Keeps({ status }: { status: RegionStatus }) {
  if (!status.storage) return null;
  return (
    <section className="hl-section">
      <h3 className="hl-title">What Pheasant keeps</h3>
      {status.storage.length ? (
        <ul className="hl-rows">
          {status.storage.map((kind) => (
            <li key={kind.kind} className="hl-row">
              <span className="hl-row__name">{kind.label}</span>
              <span className="hl-row__value">{gigabytes(kind.bytes)}</span>
              <span className="hl-row__note muted small">{noteFor(kind)}</span>
            </li>
          ))}
        </ul>
      ) : <p className="muted small">The first measurement takes a few minutes.</p>}
      {status.measured_at ? <p className="muted small">Measured {new Date(status.measured_at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}.</p> : null}
    </section>
  );
}

function noteFor(kind: { kind: string; count: number | null; next_leaves_at?: string }): string {
  const count = kind.count?.toLocaleString();
  if (kind.kind === "documents") return `${count} ${kind.count === 1 ? "document" : "documents"}`;
  if (kind.kind === "vectors") return "For matching by meaning";
  if (kind.kind === "history") return `${count} ${kind.count === 1 ? "copy" : "copies"}`;
  if (kind.kind === "held") return kind.next_leaves_at ? `Oldest ${leaves(kind.next_leaves_at)}` : "Nothing is held";
  return "";
}
