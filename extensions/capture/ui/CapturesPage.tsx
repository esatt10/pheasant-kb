import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { PickItem, itemMark } from "@pheasant/ui/agent/OpenItem";
import { Button, SegmentedControl, serviceErrorMessage, type SegmentedOption } from "@pheasant/ui/components/form";
import { getActiveKnowledgeBase } from "@pheasant/ui/api/client";
import { knowledgeBases } from "@pheasant/ui/api/knowledgeBases";
import { useSession } from "@pheasant/ui/state/session";
import { captureApi } from "./api";
import { EmptyTab } from "./EmptyTab";
import { PrivacyMark } from "./Marks";
import { capturesQuery, dayLabel, hostOf, originLabel, safeHref, seenIn, type CaptureFilter } from "./model";
import type { CaptureSummary } from "./types";

const FILTER_OPTIONS: SegmentedOption<CaptureFilter>[] = [
  { value: "all", label: "All" },
  { value: "added", label: "Added" },
];

export function CapturesPage({ focus = null }: { focus?: string | null }) {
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
  const listed = captures.data?.captures ?? [];
  const asked = useQuery({
    queryKey: ["captures", "one", focus],
    queryFn: () => captureApi.capture(focus as string),
    enabled: Boolean(focus) && captures.data !== undefined && !listed.some((row) => row.capture_id === focus),
    retry: false,
  });
  const rows = asked.data ? [asked.data, ...listed] : listed;
  const focused = useRef<HTMLLIElement>(null);
  const focusShown = rows.some((row) => row.capture_id === focus);
  useEffect(() => {
    if (focusShown) focused.current?.scrollIntoView({ block: "center" });
  }, [focusShown, focus]);
  return (
    <div className="captures-page">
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
        filter === "added" ? (
          <p className="muted">Nothing added yet. Added pages are the ones an agent keeps for you.</p>
        ) : (
          <EmptyTab title="Nothing saved yet">
            <p>
              A capture is a page you chose to keep, with the passages you highlighted and your note. It becomes
              searchable like any document, and an answer that uses it says it is yours.
            </p>
            <p>
              Press Ctrl+Shift+S on a page once the browser extension is connected, or ask your agent to save the page
              it is reading. The steps are under Get started.
            </p>
          </EmptyTab>
        )
      ) : null}
      {mark.isError ? <p className="error">{serviceErrorMessage(mark.error, "The mark could not be changed.")}</p> : null}
      {open.isError ? <p className="error">{serviceErrorMessage(open.error, "The capture could not be opened.")}</p> : null}
      <ul className="captures-page__list" aria-label="Captures">
        {rows.map((capture) => {
          const href = safeHref(capture.url);
          return (
            <li
              key={capture.capture_id}
              {...itemMark("capture", capture.capture_id)}
              ref={capture.capture_id === focus ? focused : undefined}
              className={`capture-row${capture.capture_id === focus ? " capture-row--focus" : ""}`}
            >
              <div className="capture-row__head">
                <PickItem kind="capture" id={capture.capture_id} name={capture.title || hostOf(capture.url)} />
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
