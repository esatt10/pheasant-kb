import { useMutation } from "@tanstack/react-query";
import { getActiveKnowledgeBase, request } from "../api/client";
import { Button, serviceErrorMessage } from "../components/form";

export function FolderMark({ source, path }: { source: string; path: string }) {
  const mark = useMutation({
    mutationFn: (isPrivate: boolean) =>
      request<unknown>("/documents/private", {
        method: "PATCH",
        body: JSON.stringify({
          source,
          path,
          private: isPrivate,
          folder: true,
          knowledge_base: getActiveKnowledgeBase() || null,
        }),
      }),
  });
  return (
    <span className="folder-mark">
      <Button
        variant="plain"
        size="small"
        className="scope-toggle"
        data-permission="knowledge.use"
        pending={mark.isPending && mark.variables === true}
        onClick={() => mark.mutate(true)}
      >
        Make private
      </Button>
      <Button
        variant="plain"
        size="small"
        className="scope-toggle"
        data-permission="knowledge.use"
        pending={mark.isPending && mark.variables === false}
        onClick={() => mark.mutate(false)}
      >
        Make shared
      </Button>
      {mark.isSuccess ? <span className="small muted">{mark.variables ? "Folder is private" : "Folder is shared"}</span> : null}
      {mark.isError ? <span className="error small">{serviceErrorMessage(mark.error, "The folder was not changed.")}</span> : null}
    </span>
  );
}
