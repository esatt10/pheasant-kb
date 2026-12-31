import { useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { knowledgeBases } from "../api/knowledgeBases";
import type { ChatAnswer, Citation, LateChecks } from "../api/types";
import { AnswerBody } from "../chat/AnswerBody";
import { HowAnswered, TrustLine } from "../chat/AnswerChrome";
import { ConflictCard, TraceCard } from "../chat/AnswerExtras";
import { SpeedLedger, StillChecking, useLateChecks } from "../chat/SpeedLedger";
import { withLate } from "../chat/speedModel";
import { McpAppFrame } from "../chat/McpAppFrame";
import { citedFile, openable, webLink } from "../chat/SourceStrip";
import { Button } from "../components/form";
import { Listen } from "../speech/Listen";
import { useSession } from "../state/session";
import { useAim } from "./aim";
import { placeLabel } from "../browser/moments";
import { citedBases } from "./workspaceModel";

export function AgentAnswer({ answer: given, onSay }: { answer: ChatAnswer; onSay: (text: string) => void }) {
  const said = useRef<HTMLDivElement>(null);
  const [told, setTold] = useState<LateChecks | null>(null);
  const checking = useLateChecks(told ? { ...given, late: told } : given, setTold);
  const answer = useMemo(() => (told ? withLate(given, told) : given), [given, told]);
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const { open } = useAim();
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, staleTime: 30_000, retry: false });
  const configured = list.data?.configured ?? "";
  const names = Object.fromEntries((list.data?.knowledge_bases ?? []).map((entry) => [entry.id, entry.name]));
  const bases = citedBases(answer, names, configured);
  const visual = answer.visual ?? null;
  const frame = useMemo(() => ({ visual, citations: answer.citations, figures: answer.figures ?? [] }), [answer, visual]);
  const openCitation = (citation: Citation | undefined, base: string) => {
    if (!citation) return;
    const web = webLink(citation);
    if (web) return void window.open(web, "_blank", "noopener");
    if (!openable(citation)) return;
    open(base);
    dispatch({ type: "open-file", file: citedFile(citation) });
    navigate("/");
  };
  const cite = (index: number) => {
    const base = bases.find((one) => one.citations.some((citation) => citation.index === index));
    openCitation(base?.citations.find((citation) => citation.index === index), base?.id ?? "");
  };
  return (
    <div className="msg">
      <TrustLine answer={answer} onAgain={() => onSay(answer.question)} />
      <div className="msg__answer" ref={said}>
        <AnswerBody text={answer.answer} onCite={cite} figures={answer.figures ?? []} />
      </div>
      {visual && visual.type !== "images" ? (
        <div className="msg__visual"><McpAppFrame result={frame} title={visual.diagram?.title ?? "Visual"} /></div>
      ) : null}
      {bases.length ? (
        <section className="agent-sources" aria-label="Sources">
          {bases.map((base) => (
            <div key={base.id}>
              <h3>{base.name}</h3>
              <ul>
                {base.citations.map((citation) => (
                  <li key={citation.index}>
                    <Button variant="plain" className="agent-sources__page" disabled={!openable(citation) && !webLink(citation)} title={citation.snippet.slice(0, 300)} onClick={() => openCitation(citation, base.id)}>
                      <span className="agent-sources__n">{citation.index}</span> {citation.title || citation.relative_path || citation.url}
                      {placeLabel(citation.place) ? ` (${placeLabel(citation.place)})` : ""}
                    </Button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      ) : null}
      {answer.conflicts?.pairs?.length ? <ConflictCard pairs={answer.conflicts.pairs} onCite={cite} /> : null}
      <StillChecking on={checking} />
      {answer.withheld ? <p className="msg__hint">{answer.withheld} {answer.withheld === 1 ? "document is" : "documents are"} not shared with you, so this answer leaves {answer.withheld === 1 ? "it" : "them"} out.</p> : null}
      {answer.error ? <p className="error small">{answer.error}</p> : null}
      <div className="msg__actions" role="group" aria-label="This answer">
        <Listen item={{ kind: "text", text: answer.answer }} target={said} answers />
        <Button size="small" onClick={() => onSay("That's wrong")} title="Give the right answer. It is used from now on">Correct this</Button>
      </div>
      <SpeedLedger timings={answer.timings} />
      {answer.steps?.length ? <HowAnswered answer={answer}><TraceCard answer={answer} /></HowAnswered> : null}
    </div>
  );
}
