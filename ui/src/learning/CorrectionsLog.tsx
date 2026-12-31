import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Field, Select, TextInput, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { learningApi, type Correction, type CorrectionState } from "./api";
import { endOfDay } from "./model";
import "./learning.css";

const STATES: Record<CorrectionState, string> = {
  active: "In use",
  proposed: "Waiting for a person",
  replaced: "Replaced by a later one",
  undone: "Undone",
};
const when = (iso: string) => new Date(iso).toLocaleString();

export function CorrectionsLog() {
  const [state, setState] = useState("");
  const [day, setDay] = useState("");
  const [offset, setOffset] = useState(0);
  const asOf = endOfDay(day);
  const list = useQuery({
    queryKey: ["corrections", state, asOf, offset],
    queryFn: () => learningApi.corrections({ state, as_of: asOf, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.corrections ?? [];
  return (
    <>
      <p className="muted">Every right answer someone gave, kept for good. Say one in the chat, such as “@agent That&apos;s wrong, it is 500”.</p>
      <div className="learnlog__filters">
        <Field label="Show">
          <Select value={state} onChange={(event) => { setState(event.target.value); setOffset(0); }}>
            <option value="">All</option>
            {Object.entries(STATES).map(([value, label]) => <option key={value} value={value}>{label}{list.data ? ` (${list.data.counts[value as CorrectionState]})` : ""}</option>)}
          </Select>
        </Field>
        <Field label="As it was on">
          <TextInput type="date" value={day} onChange={(event) => { setDay(event.target.value); setOffset(0); }} />
        </Field>
      </div>
      {list.isLoading ? <SkeletonRows label="Loading corrections" /> : null}
      {list.isError ? <p className="error" role="alert">{serviceErrorMessage(list.error)}</p> : null}
      {list.data && !rows.length ? <p>No corrections{state || day ? " match" : " yet"}.</p> : null}
      <ul className="learnlog">{rows.map((one) => <Row key={one.id} one={one} past={Boolean(day)} />)}</ul>
      {offset || list.data?.next_offset ? (
        <div className="fixcard__actions">
          <Button size="small" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>Newer</Button>
          <Button size="small" disabled={!list.data?.next_offset} onClick={() => setOffset(list.data!.next_offset!)}>Older</Button>
        </div>
      ) : null}
    </>
  );
}

function Row({ one, past }: { one: Correction; past: boolean }) {
  const client = useQueryClient();
  const act = useMutation({
    mutationFn: (what: "undo" | "accept" | "reject") => (what === "undo" ? learningApi.undoCorrection(one.id) : learningApi.decide(one.id, what)),
    onSuccess: () => client.invalidateQueries(),
  });
  const about = one.field?.label ?? one.question ?? one.documents[0]?.path ?? "An answer";
  return (
    <li>
      <div className="learnlog__what">
        <strong>{about}</strong>
        <span>{one.wrong ? <><del>{one.wrong}</del> <span aria-hidden="true">→</span> </> : null}<ins>{one.correct}</ins></span>
        <span className="muted small">
          {STATES[one.state]}. Given {when(one.created_at)}{one.person ? ` by ${one.person}` : ""}{one.until ? `, ended ${when(one.until)}` : ""}
        </span>
        {one.undo_note ? <span className="small">{one.undo_note}</span> : null}
        {act.isError ? <span className="error small">{serviceErrorMessage(act.error)}</span> : null}
      </div>
      {past ? null : (
        <div className="fixcard__actions">
          {one.can_decide ? <Button size="small" variant="primary" pending={act.isPending} onClick={() => act.mutate("accept")}>Use it</Button> : null}
          {one.can_decide ? <Button size="small" onClick={() => act.mutate("reject")}>Reject</Button> : one.can_undo ? <Button size="small" pending={act.isPending} onClick={() => act.mutate("undo")} aria-label={`Undo: ${about}`}>Undo</Button> : null}
        </div>
      )}
    </li>
  );
}
