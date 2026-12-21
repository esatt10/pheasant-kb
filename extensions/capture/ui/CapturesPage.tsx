import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Button, SegmentedControl, serviceErrorMessage, type SegmentedOption } from "@pheasant/ui/components/form";
import { getActiveKnowledgeBase } from "@pheasant/ui/api/client";
import { knowledgeBases } from "@pheasant/ui/api/knowledgeBases";
import { useSession } from "@pheasant/ui/state/session";
import { captureApi } from "./api";
import { PrivacyMark } from "./Marks";
import { capturesQuery, dayLabel, hostOf, originLabel, safeHref, seenIn, type CaptureFilter } from "./model";
import type { CaptureSummary } from "./types";

const FILTER_OPTIONS: SegmentedOption<CaptureFilter>[] = [
  { value: "all", label: "All" },
  { value: "added", label: "Added" },
];

export function CapturesPage() {
  const [filter, setFilter] = useState<CaptureFilter>("all");
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const queryClient = useQueryClient();
  const captures = useQuery({
    queryKey: ["captures", filter],
    queryFn: () => captureApi.captures(capturesQuery(filter)),
    retry: false,
  });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["captures"] });
  const mark = useMutation({
    mutationFn: ({ id, isPrivate }: { id: string; isPrivate: boolean }) => captureApi.setPrivate(id, isPrivate),
    onSuccess: refresh,
  });
  const open = useMutation({
    mutationFn: (capture: CaptureSummary) => captureApi.capture(capture.capture_id),
    onSuccess: (detail) => {
      dispatch({
        type: "open-file",
        file: {
          source: detail.source,
          path: detail.path,
          highlights: detail.highlight_items.map((item) => item.exact),
        },
      });
      navigate("/");
    },
  });
  const knowledge = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false });
  const activeId = getActiveKnowledgeBase() || knowledge.data?.configured || "";
  const entry = knowledge.data?.knowledge_bases.find((row) => row.id === activeId);
  const kbMark = useMutation({
    mutationFn: (isPrivate: boolean) => knowledgeBases.update(activeId, { visibility: isPrivate ? "owner" : "everyone" }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] }),
  });
  const trail = useQuery({ queryKey: ["trail-sessions"], queryFn: () => captureApi.trailSessions(), retry: false });
  const sessions = trail.data?.sessions ?? [];
  const rows = captures.data?.captures ?? [];
  return (
    <div className="page captures-page">
      <h1>Captures</h1>
      <p className="muted">
        Pages you saved, with the highlights and notes you made. Each one is searchable like any document.
      </p>
      <div className="captures-page__bar">
        <SegmentedControl aria-label="Show" value={filter} onChange={setFilter} options={FILTER_OPTIONS} />
      </div>
      {entry ? (
        <p className="captures-page__kb small">
          Knowledge base <strong>{entry.name}</strong>
          {entry.visibility === "members" ? " · shared with its members" : ""}
          <PrivacyMark
            isPrivate={entry.visibility === "owner"}
            pending={kbMark.isPending}
            onChange={(isPrivate) => kbMark.mutate(isPrivate)}
          />
        </p>
      ) : null}
      {kbMark.isError ? <p className="error">{serviceErrorMessage(kbMark.error, "The knowledge base was not changed.")}</p> : null}
      {captures.isLoading ? <p className="muted">Loading…</p> : null}
      {captures.isError ? <p className="error">{serviceErrorMessage(captures.error, "Captures could not be loaded.")}</p> : null}
      {captures.data && rows.length === 0 ? (
        <p className="muted">
          {filter === "added" ? "Nothing added yet." : "No captures yet. Save a page with the browser extension."}
        </p>
      ) : null}
      {mark.isError ? <p className="error">{serviceErrorMessage(mark.error, "The mark could not be changed.")}</p> : null}
      {open.isError ? <p className="error">{serviceErrorMessage(open.error, "The capture could not be opened.")}</p> : null}
      <ul className="captures-page__list" aria-label="Captures">
        {rows.map((capture) => {
          const href = safeHref(capture.url);
          return (
            <li key={capture.capture_id} className="capture-row">
              <div className="capture-row__head">
                <h2 className="capture-row__title">{capture.title || hostOf(capture.url)}</h2>
                <span className="pill">{originLabel(capture.origin)}</span>
              </div>
              <p className="small muted">
                {hostOf(capture.url)} · {dayLabel(capture.captured_at)}
                {capture.highlights > 0 ? ` · ${capture.highlights} highlight${capture.highlights === 1 ? "" : "s"}` : ""}
              </p>
              {capture.note ? <p className="capture-row__note">{capture.note}</p> : null}
              {seenIn(sessions, capture.capture_id).length > 0 ? (
                <p className="small muted capture-row__seen">Seen in {seenIn(sessions, capture.capture_id).join("; ")}</p>
              ) : null}
              <div className="capture-row__actions">
                <Button size="small" pending={open.isPending} onClick={() => open.mutate(capture)}>
                  Open
                </Button>
                <Button size="small" variant="ghost" onClick={() => navigate(`/?capture=${encodeURIComponent(capture.capture_id)}`)}>
                  Ask about this
                </Button>
                {href ? (
                  <a className="small" href={href} target="_blank" rel="noopener noreferrer">
                    Original page
                  </a>
                ) : null}
                <PrivacyMark
                  isPrivate={capture.private}
                  pending={mark.isPending && mark.variables?.id === capture.capture_id}
                  onChange={(isPrivate) => mark.mutate({ id: capture.capture_id, isPrivate })}
                />
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
