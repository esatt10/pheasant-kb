import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useState, type RefObject } from "react";
import { Button, Checkbox, Select } from "../components/form";
import { clearSpoken, markSpoken } from "../browser/passage";
import { speechApi, type SpeechItem } from "./api";
import { SPEEDS } from "./choices";
import { choose, partNow, start, step, stop, toggle, usePlayer } from "./player";
import "./speech.css";

const LIT = "cite-chip--spoken";

export interface ListenProps {
  item: SpeechItem;
  target?: RefObject<HTMLElement>;
  pages?: Record<number, string>;
  auto?: boolean;
  answers?: boolean;
}

export default function ListenPlayer({ item, target, pages, auto = false, answers = false }: ListenProps) {
  const key = useId();
  const player = usePlayer();
  const [why, setWhy] = useState(false);
  const status = useQuery({ queryKey: ["speech"], queryFn: speechApi.status, staleTime: 60_000, retry: false });
  const mine = player.key === key;
  const available = status.data?.available === true;

  useEffect(() => {
    if (auto && available && player.choices.readAnswers) start(key, item);
  }, [auto, available]);
  useEffect(() => () => {
    if (mine) stop();
  }, [mine]);

  if (!status.data || (!available && !status.data.blocked)) return null;
  if (!available) {
    return (
      <>
        <Button size="small" aria-expanded={why} onClick={() => setWhy(!why)}>Listen</Button>
        {why ? <p className="listen__why muted small" role="status">Listen is off: {status.data.reason}. An Admin can name a speech server inside your network.</p> : null}
      </>
    );
  }
  return (
    <>
      <Button size="small" aria-pressed={mine} onClick={() => (mine ? stop() : start(key, item))}>{mine ? "Stop listening" : "Listen"}</Button>
      {mine ? <PlayerBar target={target} pages={pages} answers={answers} /> : null}
    </>
  );
}

function PlayerBar({ target, pages = {}, answers }: Pick<ListenProps, "target" | "pages" | "answers">) {
  const player = usePlayer();
  const voices = useQuery({ queryKey: ["speech-voices"], queryFn: speechApi.voices, staleTime: 3_600_000, retry: false });
  const [marked, setMarked] = useState(false);
  const part = partNow(player);
  const count = player.script?.parts.length ?? 0;
  const reading = [...new Set((part?.cites ?? []).map((cite) => pages[cite]).filter(Boolean))];

  useEffect(() => {
    const root = target?.current;
    if (!root || !part) return;
    setMarked(Boolean(part.shown) && markSpoken(root, part.shown));
    const lit = part.cites.flatMap((cite) => [...root.querySelectorAll(`[data-cite="${cite}"]`)]);
    lit.forEach((chip) => chip.classList.add(LIT));
    return () => {
      clearSpoken();
      lit.forEach((chip) => chip.classList.remove(LIT));
    };
  }, [part, target]);

  return (
    <div className="listen" role="group" aria-label="Listen">
      <div className="listen__row">
        <Button size="small" onClick={() => step(-1)} disabled={player.at === 0} aria-label="Previous sentence">←</Button>
        <Button size="small" variant="primary" onClick={toggle}>{player.playing ? "Pause" : "Play"}</Button>
        <Button size="small" onClick={() => step(1)} disabled={player.at + 1 >= count} aria-label="Next sentence">→</Button>
        <label className="listen__choice small">Speed
          <Select value={String(player.choices.speed)} onChange={(event) => choose({ speed: Number(event.target.value) })}>
            {SPEEDS.map((speed) => <option key={speed} value={String(speed)}>{speed}×</option>)}
          </Select>
        </label>
        {voices.data && voices.data.voices.length > 1 ? (
          <label className="listen__choice small">Voice
            <Select value={player.choices.voice ?? voices.data.default ?? ""} onChange={(event) => choose({ voice: event.target.value })}>
              {voices.data.voices.map((voice) => <option key={voice.id} value={voice.id}>{voice.name}</option>)}
            </Select>
          </label>
        ) : null}
        {answers ? <Checkbox label="Read new answers to me" checked={player.choices.readAnswers} onChange={(event) => choose({ readAnswers: event.target.checked })} /> : null}
      </div>
      {part && !marked ? <p className="listen__line">{part.text}</p> : null}
      <p className="muted small" role="status">
        {player.loading ? "Getting the sound ready. " : ""}
        {reading.length ? `Now reading from ${reading.join(", ")}. ` : ""}
        This voice is AI-generated.
        {player.script?.cut ? " Only the first part is read, because this is long." : ""}
      </p>
      {player.error ? <p className="error small" role="alert">{player.error}</p> : null}
    </div>
  );
}
