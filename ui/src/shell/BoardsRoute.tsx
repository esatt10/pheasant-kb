import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { onApiAuthChanged, onApiAuthRequired } from "../api/client";
import { PrivateCanvas } from "../graph/PrivateCanvas";

/** Never carry a private board across a change of identity. */
export function BoardsRoute() {
  const navigate = useNavigate();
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
  return <PrivateCanvas key={identity} onExplore={() => navigate("/graph")} />;
}
