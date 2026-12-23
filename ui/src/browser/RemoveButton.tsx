import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useActiveKnowledgeBase } from "../api/activeKnowledgeBase";
import { api } from "../api/client";
import { isComposed, isReadOnlySource } from "../sources/composed";
import { useArchiveRefresh } from "./archive";
import { Button } from "../components/form";

export function RemoveButton({
  source,
  path,
  onRemoved,
  kind = "file",
}: {
  source: string;
  path: string;
  onRemoved: () => void;
  kind?: "file" | "folder" | "source";
}) {
  const [armed, setArmed] = useState(false);
  const refresh = useArchiveRefresh();
  const composed = isComposed(useActiveKnowledgeBase().entry);
  const held = useQuery({ queryKey: ["sources"], queryFn: api.sources, enabled: composed });
  const readOnly = isReadOnlySource(composed, held.data?.find((row) => row.name === source));
  const target = `${source}/${path}`;
  const folder = kind === "folder";
  const remove = useMutation({
    mutationFn: async () => {
      if (kind === "source") return (await api.removeSource(source)).status === "removal_queued";
      if (folder) await api.archiveFolders([target]);
      else await api.archiveDocuments([target]);
      return false;
    },
    onSuccess: (queued) => {
      refresh({ again: queued });
      onRemoved();
    },
  });
  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(false), 4000);
    return () => window.clearTimeout(timer);
  }, [armed]);

  const label = kind === "source" ? "Remove source" : folder ? "Remove folder" : "Remove";
  const confirm = kind === "source" ? "Confirm remove source" : "Confirm remove";
  const title = kind === "source"
    ? `Remove the source "${source}", including its indexed content and any uploaded files.`
    : `Remove ${folder ? "every document in " : ""}${target} from the index and keep it out of later syncs. ` +
      "Files from a folder can be reinstated from the Removed list; uploaded files are deleted.";

  if (readOnly) return null;
  return (
    <>
      <Button variant="plain" data-permission="sources.manage"
        className={`scope-toggle scope-toggle--remove${armed ? " scope-toggle--armed" : ""}`}
        disabled={remove.isPending}
        onClick={() => (armed ? remove.mutate() : setArmed(true))}
        title={armed ? `Click again to confirm. ${title}` : title}
      >
        <span className="scope-toggle__icon" aria-hidden>
          🗑
        </span>
        {remove.isPending ? "Removing…" : armed ? confirm : label}
      </Button>
      {remove.isError ? (
        <span className="error small" role="alert">
          {(remove.error as Error).message}
        </span>
      ) : null}
    </>
  );
}
