import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { IngestFix, IngestMonitor as Monitor } from "../api/types";
import { UploadDrop } from "../components/UploadDrop";
import { usePermissions } from "../state/permissions";
import { Button } from "../components/form";

type Item = Monitor["sources"][number]["unreadable"]["items"][number];

export function UnreadableItem({ source, entry, renderer }: { source: string; entry: Item; renderer: boolean }) {
  const client = useQueryClient();
  const { can } = usePermissions();
  const [note, setNote] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const fix = useMutation({
    mutationFn: async (action: IngestFix["action"]) => {
      if (action === "retry_now") {
        await api.recheckDocuments(source, [entry.path], "now");
        return "Retrying now; Activity shows the sync.";
      }
      if (action === "retry_tonight") {
        const answer = await api.recheckDocuments(source, [entry.path], "tonight");
        const at = answer.due_at ? new Date(answer.due_at).toLocaleString() : "tonight";
        return `Due again at ${at}; the next scheduled sync after that reads it.`;
      }
      if (action === "use_rendered") {
        await api.configurePipeline(source, { fetch: "rendered" });
        await api.recheckDocuments(source, [entry.path], "now");
        return "This source now reads script-only pages through the renderer; retrying now.";
      }
      setUploading(true);
      return null;
    },
    onSuccess: (message) => {
      if (message) setNote(message);
      void client.invalidateQueries({ queryKey: ["ingest-monitor"] });
    },
  });
  const manage = can("sources.manage");
  return (
    <li className="ingest__item">
      <div className="ingest__item-head">
        <span className={`state-chip state-chip--${entry.reason === "script_shell" ? "warn" : "error"}`}>
          {entry.reason === "script_shell" ? "script only" : "unreadable"}
        </span>
        <span className="ingest__path" title={entry.path}>
          {entry.path}
        </span>
      </div>
      {entry.error ? <div className="muted small">{entry.error}</div> : null}
      <div className="activity-row__actions">
        {entry.fixes
          .filter((option) => option.action !== "use_rendered" || renderer)
          .map((option) => (
            <Button size="small"
              key={option.action}
              data-permission={option.action === "upload_as_files" ? undefined : "sources.manage"}
              disabled={fix.isPending || (!manage && option.action !== "upload_as_files")}
              onClick={() => fix.mutate(option.action)}
            >
              {option.label}
            </Button>
          ))}
      </div>
      {note ? <div className="small">{note}</div> : null}
      {fix.error ? <div className="error small">{(fix.error as Error).message}</div> : null}
      {uploading ? (
        <div className="ingest__upload">
          <p className="muted small">
            Save the page or file where you can read it, then drop it here: it is indexed as an upload, beside{" "}
            {source}.
          </p>
          <UploadDrop onUploaded={() => setUploading(false)} />
        </div>
      ) : null}
    </li>
  );
}
