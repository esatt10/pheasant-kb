import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { useActivity } from "../activity/ActivityProvider";
import { badge } from "../admin/health/model";
import { Button } from "./form";
import { useRegionStatus } from "../hooks/useRegion";
import { usePermissions } from "../state/permissions";
import "../admin/health/health.css";

export function HealthBadge() {
  const { connection } = useActivity();
  const { can } = usePermissions();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLSpanElement>(null);
  const delivering = connection === "live" || connection === "polling";
  const region = useRegionStatus();
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    enabled: !delivering,
    refetchInterval: delivering ? false : 15000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);
  const reachable = delivering || health.data?.status === "ok" || health.isLoading || connection === "connecting";
  const { label, tone } = badge(region.data, reachable);
  const message = reachable ? region.data?.health_message ?? "Pheasant is answering." : "Pheasant isn't answering. It checks again by itself.";
  return (
    <span className="topbar__account" ref={root}>
      <Button
        variant="plain" type="button" className={`health-badge health-badge--button${tone === "ok" ? "" : " health-badge--told"}`}
        title={message} aria-label={`Health: ${label}`} aria-expanded={can("security.manage") ? undefined : open}
        onClick={() => (can("security.manage") ? navigate("/admin?tab=health") : setOpen((value) => !value))}
      >
        <span className={`health-badge__dot${tone === "ok" ? "" : ` health-badge__dot--${tone}`}`} />
        <span className="health-badge__label" role="status">{label}</span>
      </Button>
      {open ? <div className="menu health-pop" role="note">{message}</div> : null}
    </span>
  );
}
