import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, serviceErrorMessage } from "@pheasant/ui/components/form";
import { historyApi } from "./api";
import { dayKey, dayTitle, plural } from "./model";
import { Failure, OpenConversation } from "./parts";
import type { Line } from "./types";

export function PatternsView() {
  const found = useQuery({ queryKey: ["ai-history", "patterns"], queryFn: historyApi.patterns });
  const parquet = useMutation({ mutationFn: historyApi.parquet });
  if (found.isLoading) return <p className="muted">Loading…</p>;
  if (found.isError || !found.data) return <p className="error">{serviceErrorMessage(found.error, "Patterns could not be loaded.")}</p>;
  const { products, asked_again: again, disagreed, never_confirmed: unconfirmed } = found.data;
  const most = Math.max(1, ...products.map((product) => product.exchanges));
  return (
    <section aria-label="Patterns">
      <h2 className="aih-day">Exchanges by product</h2>
      <ul className="aih-bars">
        {products.map((product) => (
          <li key={product.id}>
            <b>{product.name}</b>
            <span className="aih-bars__track" aria-hidden="true"><i style={{ width: `${(product.exchanges / most) * 100}%` }} /></span>
            <span>{product.exchanges.toLocaleString()}</span>
          </li>
        ))}
      </ul>
      <h2 className="aih-day">Asked again</h2>
      {again.length === 0 ? <p className="small muted">No question came up in 3 or more conversations.</p> : null}
      <ul className="aih-rows">
        {again.map((item) => (
          <li key={item.asked[0]?.turn ?? item.last_at} className="aih-row">
            <div>
              {item.asked[0] ? <Quote line={item.asked[0]} /> : null}
              <p className="small muted">In {plural(item.products, "product")}</p>
            </div>
            <span className="aih-row__age">{plural(item.times, "time")}</span>
          </li>
        ))}
      </ul>
      <h2 className="aih-day">Assistants disagreed</h2>
      {disagreed.length === 0 ? <p className="small muted">None found. pheasant compares two assistants’ lines only when an answer cites both.</p> : null}
      <ul className="aih-rows">
        {disagreed.map((item) => (
          <li key={item.lines.map((line) => line.turn).join("+")} className="aih-row aih-row--stack">
            {item.lines.map((line) => <Quote key={line.turn} line={line} />)}
          </li>
        ))}
      </ul>
      <h2 className="aih-day">Used but never confirmed</h2>
      {unconfirmed.length === 0 ? <p className="small muted">Your agents haven’t been given an assistant’s line you haven’t judged.</p> : null}
      <ul className="aih-rows">
        {unconfirmed.map((line) => (
          <li key={line.turn} className="aih-row">
            <Quote line={line} />
            <span className="aih-row__age">Given {plural(line.times, "time")}</span>
          </li>
        ))}
      </ul>
      <p className="small muted">Counted from your rows, without a model. Tokens and cost stay blank, because the products don’t report them.</p>
      <Button size="small" pending={parquet.isPending} onClick={() => parquet.mutate()}>Download every line as Parquet</Button>
      <Failure error={parquet.error} fallback="The file could not be made." />
    </section>
  );
}

function Quote({ line }: { line: Line }) {
  return (
    <div>
      <p className="aih-line__text">“{line.text}”</p>
      <p className="small muted">
        {line.speaker} · {dayTitle(dayKey(line.at))} · <OpenConversation id={line.conversation.id} turn={line.turn}>Open the conversation</OpenConversation>
      </p>
    </div>
  );
}
