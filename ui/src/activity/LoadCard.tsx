import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { LoadStage } from "../api/types";
import { Button } from "../components/form";
import { useActivity } from "./ActivityProvider";
import { headline, loadItems, receiptText, stageText, waitText, type LoadItem } from "./loadModel";
import { caption } from "./model";

const STAGES = [
  ["words", "Words"],
  ["meaning", "Meaning"],
  ["links", "Links"],
] as const;

export function LoadCard({ only }: { only?: readonly string[] }) {
  const { items } = useActivity();
  const loading = useMemo(
    () => loadItems(items).filter((item) => !only?.length || only.includes(item.source)),
    [items, only],
  );
  const names = loading.map((item) => item.source).join("\n");
  const [seen, setSeen] = useState<string[]>([]);
  useEffect(() => {
    const current = names ? names.split("\n") : [];
    setSeen((before) => (current.every((name) => before.includes(name)) ? before : [...new Set([...before, ...current])]));
  }, [names]);
  const done = seen.filter((name) => !loading.some((item) => item.source === name));
  if (!loading.length && !done.length) return null;
  return (
    <section className="load-card" aria-label="What is loading">
      <div role="status" className="load-card__status">
        {loading.map((item) => (
          <p key={item.source} className="load-card__headline">
            <strong>{item.source}</strong> {headline(item)}
          </p>
        ))}
        {done.map((name) => (
          <p key={name} className="load-card__headline">
            <strong>{name}</strong> Finished loading.
          </p>
        ))}
      </div>
      {loading.map((item) => (
        <LoadRow key={item.source} item={item} detail={items.find((one) => one.source === item.source && one.active)} />
      ))}
      {done.map((name) => (
        <div key={name} className="load-card__done">
          <LoadedLine source={name} />
          <Button size="small" variant="ghost" aria-label={`Dismiss ${name}`} onClick={() => setSeen((before) => before.filter((one) => one !== name))}>
            Dismiss
          </Button>
        </div>
      ))}
    </section>
  );
}

function LoadRow({ item, detail }: { item: LoadItem; detail?: Parameters<typeof caption>[0] }) {
  const wait = waitText(item.waiting_for);
  return (
    <div className="load-card__row" data-source={item.source}>
      <dl className="load-card__stages">
        {STAGES.map(([key, label]) => (
          <Stage key={key} label={label} stage={item.coverage[key]} source={item.source} />
        ))}
      </dl>
      {wait ? <p className="load-card__wait small">{wait}</p> : null}
      {detail ? (
        <details className="load-card__details small">
          <summary>Details</summary>
          {caption(detail)}
        </details>
      ) : null}
    </div>
  );
}

function Stage({ label, stage, source }: { label: string; stage: LoadStage; source: string }) {
  return (
    <div className="load-card__stage">
      <dt>{label}</dt>
      <dd>
        {stage.percent !== null && stage.state !== "off" ? (
          <progress max={100} value={stage.percent} aria-label={`${source}: ${label}`} />
        ) : null}
        <span>{stageText(stage)}</span>
      </dd>
    </div>
  );
}

function LoadedLine({ source }: { source: string }) {
  const answer = useQuery({ queryKey: ["load-receipt", source], queryFn: () => api.loadReceipt(source), staleTime: 60_000 });
  const receipt = answer.data?.receipt;
  if (answer.isLoading) return <span className="muted small">Reading what was loaded…</span>;
  if (!receipt) return <span className="muted small">No record of this load is available.</span>;
  return (
    <div className="load-card__receipt small">
      <span>{receiptText(receipt)}</span>
      {receipt.left_out_sample.length ? (
        <ul>
          {receipt.left_out_sample.slice(0, 5).map((one, index) => (
            <li key={`${one.path}-${index}`}>
              {one.path ?? "An item"}: {one.error ?? "could not be read"}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function LoadedDetails({ source }: { source: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="load-card__details small" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>What was loaded</summary>
      {open ? <LoadedLine source={source} /> : null}
    </details>
  );
}
