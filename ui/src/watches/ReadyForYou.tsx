import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useAim } from "../agent/aim";
import { Button, Field, Switch, TextArea, serviceErrorMessage } from "../components/form";
import { PageLinks } from "../findings/PageLinks";
import { preparedApi, type LogLine, type PreparedItem, type PreparedView } from "./api";
import { Listen } from "../speech/Listen";
import { doLabel, logSays, spentSays, usedSays } from "./model";

export function ReadyForYou({ view, chosen }: { view: PreparedView; chosen: string | null }) {
  const client = useQueryClient();
  const [log, setLog] = useState(false);
  const refresh = () => client.invalidateQueries({ queryKey: ["prepared"] });
  const turn = useMutation({ mutationFn: preparedApi.turn, onSettled: refresh });
  return (
    <div className="ready">
      {view.available ? (
        <Switch checked={view.on} disabled={turn.isPending} onCheckedChange={(on) => turn.mutate(on)} label="Prepare work for me when something I use changes" />
      ) : null}
      {turn.isError ? <p className="error small" role="alert">{serviceErrorMessage(turn.error)}</p> : null}
      {view.available && view.on && view.mode !== "running" ? (
        <p className="msg__hint">{view.mode === "counting" ? "The agent only counts what it would do for now." : "The agent is not switched on yet. An Admin can start it."}</p>
      ) : null}
      {!view.ready.length ? <p className="muted">Nothing is ready for you right now.</p> : null}
      <ul className="ready__list">
        {view.ready.map((item) => <PreparedCard key={item.id} item={item} chosen={item.id === chosen} onDone={refresh} />)}
      </ul>
      {view.digest.length || view.digest_lines.length ? (
        <section aria-label="Digest">
          <h2>Digest</h2>
          <ul className="ready__list">{view.digest.map((item) => <PreparedCard key={item.id} item={item} chosen={item.id === chosen} onDone={refresh} />)}</ul>
          <Lines lines={view.digest_lines} />
        </section>
      ) : null}
      {view.on || view.quiet.events ? (
        <section aria-label="Stayed quiet">
          <p className="small">
            Stayed quiet: {view.quiet.events} {view.quiet.events === 1 ? "change" : "changes"} since yesterday.{" "}
            {view.quiet.events ? <Button variant="ghost" size="small" aria-expanded={log} onClick={() => setLog(!log)}>{log ? "Close the log" : "Open the log"}</Button> : null}
          </p>
          {log ? <Lines lines={view.quiet.lines} /> : null}
          <p className="muted small">{usedSays(view.week)} {spentSays(view.week)}</p>
        </section>
      ) : null}
    </div>
  );
}

function Lines({ lines }: { lines: LogLine[] }) {
  return (
    <ul className="ready__log">
      {lines.map((line) => <li key={`${line.day}/${line.kind}`} className="small">{logSays(line)}</li>)}
    </ul>
  );
}

export function PreparedCard({ item, chosen, onDone, onSettled }: { item: PreparedItem; chosen: boolean; onDone: () => void; onSettled?: (action: "use" | "not_useful") => void }) {
  const here = useRef<HTMLLIElement | null>(null);
  const { at } = useAim();
  const [changing, setChanging] = useState(false);
  const [pages, setPages] = useState(false);
  const [edits, setEdits] = useState<Record<string, string>>(() => Object.fromEntries(item.edits.map((edit) => [edit.sentence, edit.text])));
  const [text, setText] = useState(item.text ?? "");
  const act = useMutation({
    mutationFn: (action: "use" | "not_useful") =>
      at(() =>
        action === "use" && changing
          ? preparedApi.act(item, action, item.edits.length ? edits : undefined, item.text !== null ? text : undefined)
          : preparedApi.act(item, action),
      ),
    onSuccess: (found, action) => {
      if (found.error) return;
      onSettled?.(action);
      onDone();
    },
    onError: onDone,
  });
  useEffect(() => {
    if (chosen) here.current?.scrollIntoView({ block: "center" });
  }, [chosen]);
  const usable = item.edits.length > 0 || item.text !== null;
  return (
    <li ref={here} className={`ready__item${chosen ? " ready__item--chosen" : ""}`} data-item={item.id}>
      <p className="ready__title">{item.title}</p>
      {item.summary ? <p>{item.summary}</p> : null}
      {item.edits.map((edit) => (
        <div key={edit.sentence} className="ready__edit">
          <p className="ready__before"><span className="muted small">Now: </span>{edit.before}</p>
          {changing ? (
            <Field label="New wording"><TextArea rows={2} value={edits[edit.sentence]} onChange={(event) => setEdits({ ...edits, [edit.sentence]: event.target.value })} /></Field>
          ) : <p><span className="muted small">New: </span>{edit.text}</p>}
        </div>
      ))}
      {item.text !== null ? (
        changing ? <Field label="What is posted"><TextArea rows={6} value={text} onChange={(event) => setText(event.target.value)} /></Field> : <p className="ready__text">{item.text}</p>
      ) : null}
      <p className="muted small">Why you: {item.why}</p>
      <div className="ready__actions">
        {usable ? <Button size="small" variant="primary" pending={act.isPending} onClick={() => act.mutate("use")}>{doLabel(item)}</Button> : null}
        {usable && !changing ? <Button size="small" onClick={() => setChanging(true)}>Change it first</Button> : null}
        {item.sources.length ? <Button size="small" aria-expanded={pages} onClick={() => setPages(!pages)}>{pages ? "Hide the pages" : "See the pages"}</Button> : null}
        <Listen item={{ kind: "prepared", id: item.id }} target={here} />
        <Button size="small" variant="ghost" disabled={act.isPending} onClick={() => act.mutate("not_useful")}>Not useful</Button>
      </div>
      {pages ? <PageLinks pages={item.sources} /> : null}
      {act.isError ? <p className="error small" role="alert">{serviceErrorMessage(act.error)}</p> : null}
      {act.data?.error ? (
        <p className="error small" role="alert">
          {act.data.state === "not_sure" ? "It may or may not have been sent, so it is not sent again: " : "It was not sent: "}{act.data.error}
        </p>
      ) : null}
    </li>
  );
}
