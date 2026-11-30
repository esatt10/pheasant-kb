import { useSearchParams } from "react-router-dom";
import { ArtifactsPanel } from "../artifacts/ArtifactsPanel";
import { ArtifactRecords } from "../artifacts/ArtifactRecords";

export function ArtifactsPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("artifact");
  const select = (id: string | null) => {
    const next = new URLSearchParams(params);
    if (id) next.set("artifact", id);
    else next.delete("artifact");
    setParams(next);
  };
  return <div className="page">
    <h1>Artifacts</h1>
    <p className="muted">Published knowledge, composed files, reports, and the evidence behind them.</p>
    {!selected ? <ArtifactRecords /> : null}
    <ArtifactsPanel selectedId={selected} onSelect={select} />
  </div>;
}
