import { useEffect, useRef } from "react";
import { api } from "../api/client";
import type { AnswerTimings, ChatAnswer, FoundPassages, LateChecks } from "../api/types";
import { ledgerRows, ledgerSays, timeSays } from "./speedModel";
import "./speed.css";

const ROUNDS = 8;

export function SpeedLedger({ timings }: { timings?: AnswerTimings }) {
  if (!timings) return null;
  return (
    <details className="how-answered speed-ledger">
      <summary>
        <span className="how-answered__title">Time</span>
        <span className="how-answered__summary">{ledgerSays(timings)}</span>
      </summary>
      <div className="speed-ledger__scroll">
        <table className="speed-ledger__table">
          <thead><tr><th>Stage</th><th>Time</th><th aria-hidden="true" /><th>Model</th><th>Tokens read</th></tr></thead>
          <tbody>
            {ledgerRows(timings).map((row, at) => (
              <tr key={at} className={row.inner ? "speed-ledger__inner" : undefined}>
                <td>{row.says}{row.cut ? " (cut off)" : ""}</td>
                <td className="speed-ledger__time">{timeSays(row.ms)}</td>
                <td className="speed-ledger__lane" aria-hidden="true"><span style={{ left: `${row.from}%`, width: `${Math.max(row.share, 0.5)}%` }} /></td>
                <td>{row.model}</td>
                <td>{row.tokens}</td>
              </tr>
            ))}
            <tr>
              <td>Not named</td>
              <td className="speed-ledger__time">{timeSays(timings.unnamed_ms)}</td>
              <td colSpan={3} />
            </tr>
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function PassagesFound({ found }: { found: FoundPassages | null }) {
  if (!found?.passages.length) return null;
  const more = found.found - found.passages.length;
  return (
    <section className="passages-found" aria-label="Passages found">
      <p className="muted small">{found.found} {found.found === 1 ? "passage" : "passages"} found</p>
      <ul>
        {found.passages.map((one, at) => (
          <li key={one.chunk_id ?? at}>
            <strong>{one.title || one.relative_path}</strong>
            {one.heading_path ? <span className="muted small"> {one.heading_path}</span> : null}
            <p className="small">{one.preview}</p>
          </li>
        ))}
      </ul>
      {more > 0 ? <p className="muted small">and {more} more</p> : null}
    </section>
  );
}

export function useLateChecks(answer: ChatAnswer, onTold: (told: LateChecks) => void): boolean {
  const tell = useRef(onTold);
  tell.current = onTold;
  const waiting = answer.late?.status === "running" ? answer.late.answer : null;
  useEffect(() => {
    if (!waiting) return;
    const stop = new AbortController();
    void (async () => {
      for (let round = 0; round < ROUNDS && !stop.signal.aborted; round += 1) {
        try {
          const told = await api.answerChecks(waiting, 20, stop.signal);
          if (stop.signal.aborted) return;
          if (told.status !== "running") return tell.current(told);
        } catch {
          break;
        }
      }
      if (!stop.signal.aborted) tell.current({ answer: waiting, status: "interrupted", checks: [] });
    })();
    return () => stop.abort();
  }, [waiting]);
  return Boolean(waiting);
}

export function StillChecking({ on }: { on: boolean }) {
  return on ? <p className="msg__hint" role="status">Checking whether the sources disagree…</p> : null;
}
