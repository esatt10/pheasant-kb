import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { today } from "../chat/trustModel";
import { Button, TextInput } from "../components/form";
import { planText, resultText } from "./versions";

export function PastPagesControl({
  source,
  documents,
  label,
}: {
  source: string;
  documents?: string[];
  label: string;
}) {
  const [open, setOpen] = useState(false);
  const [day, setDay] = useState("");
  const box = useRef<HTMLSpanElement>(null);
  const queryClient = useQueryClient();
  const plan = useMutation({
    mutationFn: (asOf: string) => api.addPastPages(source, { as_of: asOf, documents, dry_run: true }),
  });
  const run = useMutation({
    mutationFn: (asOf: string) => api.addPastPages(source, { as_of: asOf, documents }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["document-versions", source] });
      void queryClient.invalidateQueries({ queryKey: ["document-content", source] });
    },
  });

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const choose = (value: string) => {
    setDay(value);
    run.reset();
    plan.reset();
    if (value) plan.mutate(value);
  };
  const failure = (plan.error ?? run.error) as Error | null;
  const status = run.data
    ? resultText(run.data)
    : plan.data
      ? planText(plan.data)
      : plan.isPending
        ? "Checking what is missing…"
        : "Pick a date to see how many pages are missing and what reading them costs.";

  return (
    <span className="export-control" ref={box} data-permission="sources.manage">
      <Button
        variant="plain"
        className={`scope-toggle${open ? " scope-toggle--active" : ""}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((value) => !value)}
        title="Read what these web pages said on a past date from Exa, and keep it as past versions"
      >
        {label}
      </Button>
      {open ? (
        <div className="export-control__panel" role="dialog" aria-label={label}>
          <div className="export-control__body">
            <p className="export-control__title">Web pages as they were on a past date</p>
            <TextInput
              type="date"
              aria-label="Past date"
              value={day}
              max={today()}
              onChange={(event) => choose(event.target.value)}
            />
            <p className="muted small" role="status">
              {status}
            </p>
            <div className="export-control__actions">
              <Button
                variant="primary"
                size="small"
                disabled={!day || !plan.data?.asked || run.isPending || Boolean(run.data && !run.data.remaining)}
                onClick={() => run.mutate(day)}
              >
                {run.isPending ? "Reading…" : run.data?.remaining ? "Read the next ones" : "Read from Exa"}
              </Button>
            </div>
            {failure ? (
              <p className="error small" role="alert">
                {failure.message}
              </p>
            ) : null}
          </div>
        </div>
      ) : null}
    </span>
  );
}

export function PastPagesButton({ source }: { source: string }) {
  const sources = useQuery({ queryKey: ["sources"], queryFn: () => api.sources() });
  const type = sources.data?.find((row) => row.name === source)?.type;
  if (type !== "web_collection") return null;
  return <PastPagesControl source={source} label="Past pages" />;
}
