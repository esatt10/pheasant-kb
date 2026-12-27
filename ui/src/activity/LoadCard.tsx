import { useCallback, useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { LoadStage } from "../api/types";
import { Button } from "../components/form";
import { useActivity } from "./ActivityProvider";
import { askable, barText, headline, loadItems, receiptText, stageText, stillDismissed, waitText, type LoadItem } from "./loadModel";
import { caption } from "./model";
import { sourceLabel } from "../util/sourceLabel";

const STAGES = [
  ["words", "Words"],
  ["meaning", "Meaning"],
  ["links", "Links"],
] as const;

export function LoadCard({ only }: { only?: readonly string[] }) {
  const { items, listing } = useActivity();
  const unfinished = useMemo(() => loadItems(items), [items]);
  const { dismissed, dismiss } = useDismissed("page", unfinished, listing !== null);
  const loading = unfinished.filter((item) => (!only?.length || only.includes(item.source)) && !dismissed.includes(item.source));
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
            <strong>{sourceLabel(item.source)}</strong> {headline(item)}
          </p>
        ))}
        {done.map((name) => (
          <p key={name} className="load-card__headline">
            <strong>{sourceLabel(name)}</strong> Finished loading.
          </p>
        ))}
      </div>
      {loading.map((item) => (
        <div key={item.source} className="load-card__loading">
          <LoadRow item={item} detail={items.find((one) => one.source === item.source && one.active)} />
          <Button
            size="small"
            variant="ghost"
            aria-label={`Dismiss ${sourceLabel(item.source)}`}
            onClick={() => {
              dismiss([item.source]);
              setSeen((before) => before.filter((one) => one !== item.source));
            }}
          >
            Dismiss
          </Button>
        </div>
      ))}
      {done.map((name) => (
        <div key={name} className="load-card__done">
          <LoadedLine source={name} />
          <Button size="small" variant="ghost" aria-label={`Dismiss ${sourceLabel(name)}`} onClick={() => setSeen((before) => before.filter((one) => one !== name))}>
            Dismiss
          </Button>
        </div>
      ))}
    </section>
  );
}

export function LoadBar({ only }: { only?: readonly string[] }) {
  const { items, listing } = useActivity();
  const behind = useMemo(() => loadItems(items).filter((item) => !askable(item.coverage)), [items]);
  const { dismissed, dismiss } = useDismissed("chat", behind, listing !== null);
  const [open, setOpen] = useState(false);
  const loading = behind.filter((item) => (!only?.length || only.includes(item.source)) && !dismissed.includes(item.source));
  if (!loading.length) return null;
  return (
    <section className="load-card load-card--bar" aria-label="What is loading">
      <div className="load-card__bar">
        <p role="status" className="load-card__headline">
          {loading.length === 1 ? <strong>{sourceLabel(loading[0].source)} </strong> : null}
          {barText(loading)}
        </p>
        <Button size="small" variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          Details
        </Button>
        <Button variant="icon" aria-label="Dismiss what is loading" onClick={() => dismiss(loading.map((item) => item.source))}>
          ×
        </Button>
      </div>
      {open ? (
        <div className="load-card__more">
          {loading.map((item) => (
            <div key={item.source}>
              {loading.length > 1 ? <strong className="small">{sourceLabel(item.source)}</strong> : null}
              <LoadRow item={item} />
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}

function readDismissed(key: string): string[] {
  try {
    const held: unknown = JSON.parse(sessionStorage.getItem(key) ?? "[]");
    return Array.isArray(held) ? held.filter((name): name is string => typeof name === "string") : [];
  } catch {
    return [];
  }
}

function useDismissed(place: "chat" | "page", loading: readonly LoadItem[], known: boolean) {
  const key = `pheasant.load-dismissed.${place}`;
  const [dismissed, setDismissed] = useState<string[]>(() => readDismissed(key));
  useEffect(() => {
    if (known) setDismissed((before) => stillDismissed(before, loading));
  }, [known, loading]);
  useEffect(() => {
    try {
      sessionStorage.setItem(key, JSON.stringify(dismissed));
    } catch {
      return;
    }
  }, [key, dismissed]);
  const dismiss = useCallback((names: string[]) => setDismissed((before) => [...new Set([...before, ...names])]), []);
  return { dismissed, dismiss };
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
