import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { HealthNeed, MemoryLimits } from "../../api/types";
import { Button } from "../../components/form";
import { usePermissions } from "../../state/permissions";
import { settingsText } from "./model";
import "./health.css";

export function NeedCard({ need, limits, onReview }: { need: HealthNeed; limits?: MemoryLimits | null; onReview?: () => void }) {
  const client = useQueryClient();
  const { can } = usePermissions();
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const decide = useMutation({
    mutationFn: (choice: "again" | "drop") => api.decideRepairs(need.repairs ?? [], choice),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["region-status"] }),
  });
  const settings = limits?.settings;
  return (
    <li className="hl-need">
      <strong className="hl-need__title">{need.title}</strong>
      <span className="hl-need__detail">{need.detail}{need.kind === "memory_limits" && settings ? " These settings fit. They apply at the next restart." : ""}</span>
      {need.kind === "memory_limits" && limits?.too_small ? <span className="hl-need__detail">{limits.too_small}</span> : null}
      {need.kind === "memory_limits" && settings ? (
        <div className="hl-need__actions">
          <Button size="small" aria-expanded={open} onClick={() => setOpen((value) => !value)}>{open ? "Hide the new settings" : "See the new settings"}</Button>
        </div>
      ) : null}
      {open && settings ? (
        <div className="hl-settings">
          <p className="small">Put these lines in the <code>.env</code> file beside <code>compose.yaml</code>, then restart Pheasant.</p>
          <pre className="mono small">{settingsText(settings)}</pre>
          <Button size="small" onClick={() => void navigator.clipboard?.writeText(settingsText(settings)).then(() => setCopied(true))}>{copied ? "Copied" : "Copy"}</Button>
        </div>
      ) : null}
      {need.kind === "disk" && onReview && can("security.manage") ? (
        <div className="hl-need__actions"><Button size="small" onClick={onReview}>Review what&apos;s large</Button></div>
      ) : null}
      {need.repairs?.length && can("security.manage") ? (
        <div className="hl-need__actions">
          <Button size="small" pending={decide.isPending} onClick={() => decide.mutate("again")}>Try again</Button>
          <Button size="small" variant="ghost" pending={decide.isPending} onClick={() => decide.mutate("drop")}>Leave it</Button>
        </div>
      ) : null}
      {decide.error ? <span className="error small" role="alert">{decide.error.message}</span> : null}
    </li>
  );
}
