import { useEffect, useState, type ReactNode } from "react";
import type { ChatAnswer } from "../api/types";
import { Button } from "../components/form";
import { howSummary, trustChips } from "./trustModel";

function useNow(ms: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(timer);
  }, [ms]);
  return now;
}

export function TrustLine({ answer, onAgain }: { answer: ChatAnswer; onAgain?: () => void }) {
  const now = useNow(15_000);
  const chips = trustChips(answer, now);
  if (!chips.length) return null;
  const line = (
    <div className="trust-line" role="list" aria-label="How far to trust this answer">
      {chips.map((chip) => (
        <span
          key={chip.key}
          role="listitem"
          className={`trust-line__chip trust-line__chip--${chip.tone}`}
          title={chip.title}
          data-chip={chip.key}
        >
          {chip.label}
        </span>
      ))}
    </div>
  );
  if (!answer.loading?.length || !onAgain) return line;
  return (
    <div className="trust-line">
      {line}
      <Button size="small" onClick={onAgain}>Ask again</Button>
    </div>
  );
}

export function HowAnswered({ answer, children }: { answer: ChatAnswer; children: ReactNode }) {
  const summary = howSummary(answer);
  return (
    <details className="how-answered">
      <summary>
        <span className="how-answered__title">How this was answered</span>
        {summary ? <span className="how-answered__summary">{summary}</span> : null}
      </summary>
      <div className="how-answered__body">{children}</div>
    </details>
  );
}
