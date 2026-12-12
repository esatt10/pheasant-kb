import { useEffect, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../api/client";
import { useArchiveRefresh } from "./archive";

/**
 * Remove a source registration, or remove documents from the index.
 * A source can be removed even if it has not indexed any documents.
 * A file or folder within a source uses `POST /documents/archive` (`documents`, or `folders` for every document
 * beneath one), the operation `archive_documents` and `@remove` call. An
 * artifacts folder retires the artifacts in it.
 *
 * Two clicks, because removing is not a view setting: the first arms the
 * button, the second removes. A folder or connector file is archived and
 * listed under **Removed** in the taxonomy view, where it can be reinstated;
 * an uploaded file is deleted.
 */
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

  return (
    <>
      <button data-permission="sources.manage"
        type="button"
        className={`scope-toggle scope-toggle--remove${armed ? " scope-toggle--armed" : ""}`}
        disabled={remove.isPending}
        onClick={() => (armed ? remove.mutate() : setArmed(true))}
        title={armed ? `Click again to confirm. ${title}` : title}
      >
        <span className="scope-toggle__icon" aria-hidden>
          🗑
        </span>
        {remove.isPending ? "Removing…" : armed ? confirm : label}
      </button>
      {remove.isError ? (
        <span className="error small" role="alert">
          {(remove.error as Error).message}
        </span>
      ) : null}
    </>
  );
}
