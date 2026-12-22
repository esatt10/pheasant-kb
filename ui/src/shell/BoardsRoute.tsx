import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { onApiAuthChanged, onApiAuthRequired } from "../api/client";
import { PrivateCanvas } from "../graph/PrivateCanvas";

export function BoardsRoute() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const union = (params.get("union") ?? "").split(",").map((id) => id.trim()).filter(Boolean);
  const [identity, setIdentity] = useState(0);
  const [locked, setLocked] = useState(false);
  useEffect(() => {
    const changed = () => { setIdentity(n => n + 1); setLocked(false); };
    const off = onApiAuthChanged(changed);
    const deny = onApiAuthRequired(() => setLocked(true));
    window.addEventListener("pheasant:local-auth-changed", changed);
    return () => { off(); deny(); window.removeEventListener("pheasant:local-auth-changed", changed); };
  }, []);
  if (locked) return <div className="page">Sign in to open private boards.</div>;
  return <PrivateCanvas key={identity} onExplore={() => navigate("/graph")} initialUnion={union} initialQuestion={params.get("q") ?? ""} />;
}
