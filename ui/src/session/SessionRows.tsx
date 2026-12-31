import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { knowledgeBases } from "../api/knowledgeBases";
import { dayLabel, today, webHint } from "../chat/trustModel";
import { Button, Checkbox, Field, Select, TextInput } from "../components/form";
import {
  choiceSays,
  listOf,
  originSays,
  rowOf,
  spentSays,
  splitList,
  textOf,
  webOf,
  type SettingRow,
} from "./settingsModel";
import type { HeldSettings } from "./useSessionSettings";
import "./session.css";

const NAMED: Record<string, string> = { length: "Answer length", web: "Web research for this answer" };
const SHOWN = ["web", "length", "reasoning", "artifacts", "live", "without_asking"];

export function SessionRows({ held, set, problem, hasLive }: HeldSettings & { hasLive: boolean }) {
  if (!held) return <p className="composer__note">Reading this session's settings…</p>;
  const rows = SHOWN.filter((name) => name !== "live" || hasLive).map((name) => rowOf(held, name));
  return (
    <div className="session-rows">
      {problem ? <p className="error small" role="alert">{problem}</p> : null}
      {rows.map((row) => (row ? <Row key={row.name} row={row} onPick={(value) => set({ [row.name]: value })} /> : null))}
      <span className="composer__note">{webHint(webOf(held))}</span>
    </div>
  );
}

function Row({ row, onPick }: { row: SettingRow; onPick: (value: string | null) => void }) {
  const mine = row.origin === "session";
  return (
    <div className={`session-row${mine ? " session-row--changed" : ""}`} data-setting={row.name}>
      <Field label={row.label} hint={originSays(row)}>
        <Select
          className="composer__depth"
          aria-label={NAMED[row.name] ?? row.label}
          title={row.says}
          value={row.value}
          disabled={row.locked}
          onChange={(event) => onPick(event.target.value)}
        >
          {row.choices.map((choice) => <option key={choice} value={choice}>{choiceSays(row.name, choice)}</option>)}
        </Select>
      </Field>
      {mine ? <Button size="small" onClick={() => onPick(null)} aria-label={`Reset ${row.label}`}>Reset</Button> : null}
    </div>
  );
}

export function AsOfRow({ held, set }: HeldSettings) {
  const day = textOf(held, "as_of");
  return (
    <>
      <label className="composer__memory" title="Answer from what was held on a past date">
        as of
        <TextInput
          type="date"
          aria-label="Answer as of a past date"
          value={day}
          max={today()}
          onChange={(event) => set({ as_of: event.target.value || null })}
        />
      </label>
      {day ? <Button size="small" onClick={() => set({ as_of: null })} title="Go back to the latest version of everything">Back to latest</Button> : null}
      <span className="composer__note">
        {day
          ? `Every question is answered as things stood on ${dayLabel(day)}, until you go back to latest. The agent changes nothing meanwhile.`
          : "Questions are answered from the latest version of everything."}
      </span>
    </>
  );
}

export function KnowledgeBaseRow({ held, set, everything }: HeldSettings & { everything: boolean }) {
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, staleTime: 30_000, retry: false });
  const bases = (list.data?.knowledge_bases ?? []).filter((one) => one.lifecycle !== "purged");
  const picked = listOf(held, "knowledge_bases");
  if (bases.length < 2) return null;
  const pick = (id: string) => set({ knowledge_bases: picked.includes(id) ? picked.filter((one) => one !== id) : [...picked, id] });
  return (
    <details className="answer-settings__union" open={picked.length > 0 || undefined}>
      <summary>
        {everything ? "Work only in some knowledge bases" : "Ask several knowledge bases together"}
        {picked.length ? ` (${picked.length})` : ""}
      </summary>
      <div role="group" aria-label={everything ? "Knowledge bases the agent works in" : "Select knowledge bases to union"}>
        {bases.map((one) => <div key={one.id} className="session-tick"><Checkbox label={one.name} checked={picked.includes(one.id)} onChange={() => pick(one.id)} /></div>)}
      </div>
      {picked.length && !everything ? (
        <div className="answer-settings__row"><Link data-permission="knowledge.build" to={`/builder?union=${encodeURIComponent(picked.join(","))}`}>Build one from these</Link></div>
      ) : null}
    </details>
  );
}

const NARROW: { name: string; label: string; hint: string; many: boolean }[] = [
  { name: "sources", label: "Only these sources", hint: "Names, separated by commas", many: true },
  { name: "source_types", label: "Only these kinds of source", hint: "For example web_collection", many: true },
  { name: "path_prefix", label: "Only this folder or file", hint: "For example docs/plans", many: false },
  { name: "exclude_documents", label: "Leave out these documents", hint: "Names, separated by commas", many: true },
];

export function NarrowRows({ held, set }: HeldSettings) {
  const used = NARROW.filter((one) => held?.session[one.name]).length;
  return (
    <details className="answer-settings__union" open={used > 0 || undefined}>
      <summary>Narrow what is asked{used ? ` (${used})` : ""}</summary>
      <div className="session-rows">
        {NARROW.map((one) => (
          <NarrowRow
            key={one.name}
            {...one}
            value={one.many ? listOf(held, one.name).join(", ") : textOf(held, one.name)}
            onSave={(text) => set({ [one.name]: one.many ? splitList(text) : text.trim() || null })}
          />
        ))}
      </div>
    </details>
  );
}

function NarrowRow({ label, hint, value, onSave }: { label: string; hint: string; value: string; onSave: (text: string) => void }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  const save = () => {
    if (text.trim() !== value) onSave(text);
  };
  return (
    <Field label={label} hint={hint}>
      <TextInput value={text} onChange={(event) => setText(event.target.value)} onBlur={save} onKeyDown={(event) => event.key === "Enter" && save()} />
    </Field>
  );
}

export function SessionLinks({ held }: Pick<HeldSettings, "held">) {
  return (
    <div className="answer-settings__row session-links">
      <span className="composer__note">{spentSays(held?.spent)}</span>
      <Link to="/agent?view=sessions">Sessions</Link>
      <Link to="/schedules">Schedules</Link>
      <Link to="/schedules?view=agent">What it may do and spend</Link>
      {held?.settings.some((row) => row.locked) ? <span className="composer__note">{held.who_can_change}</span> : null}
    </div>
  );
}
