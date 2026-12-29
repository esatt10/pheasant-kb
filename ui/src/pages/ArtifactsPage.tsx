import { lazy, Suspense } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArtifactsPanel } from "../artifacts/ArtifactsPanel";
import { Button } from "../components/form";
import { BriefPreview } from "../findings/BriefPreview";
import { FindingsPanel } from "../findings/FindingsPanel";
import { findingsApi } from "../findings/api";
import { proposalsApi } from "../proposals/api";
import { SkeletonRows } from "../components/Skeleton";
import { usePermissions } from "../state/permissions";

const ProposalsPanel = lazy(() => import("../proposals/ProposalsPanel").then((m) => ({ default: m.ProposalsPanel })));

const VIEWS = ["saved", "findings", "proposed", "told"] as const;
type View = (typeof VIEWS)[number];

export function ArtifactsPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("artifact");
  const { can } = usePermissions();
  const reviews = can("artifacts.manage");
  const view: View = VIEWS.find((name) => name === params.get("view")) ?? "saved";
  const waiting = useQuery({ queryKey: ["findings", "proposed"], queryFn: () => findingsApi.list("proposed"), refetchInterval: 60_000 });
  const noticed = useQuery({ queryKey: ["proposals", "pending"], queryFn: () => proposalsApi.list("pending"), refetchInterval: 60_000, enabled: reviews });
  const change = (name: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next);
  };
  const labels: Record<View, string> = {
    saved: "Saved",
    findings: waiting.data?.count ? `Findings (${waiting.data.count})` : "Findings",
    proposed: noticed.data?.counts.pending ? `Proposed records (${noticed.data.counts.pending})` : "Proposed records",
    told: "What agents are told",
  };
  return <div className="page">
    <h1>Artifacts</h1>
    <p className="muted">Published knowledge, composed files, reports, and the evidence behind them.</p>
    <div className="segmented" role="tablist" aria-label="View" style={{ flexWrap: "wrap", marginBottom: 14 }}>
      {VIEWS.filter((name) => name !== "proposed" || reviews || view === name).map((name) => (
        <Button key={name} variant="plain" role="tab" aria-selected={view === name} className="segmented__item" onClick={() => change("view", name === "saved" ? null : name)}>
          {labels[name]}
        </Button>
      ))}
    </div>
    {view === "findings" ? <FindingsPanel /> : view === "proposed" ? <Suspense fallback={<SkeletonRows label="Loading proposed records" />}><ProposalsPanel /></Suspense> : view === "told" ? <BriefPreview /> : <ArtifactsPanel selectedId={selected} onSelect={(id) => change("artifact", id)} />}
  </div>;
}
