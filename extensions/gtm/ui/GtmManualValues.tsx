import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { gtmApi } from "./api";
import { formatGtmValue } from "./GtmAccountBrief";
import type { GtmKeep, GtmManualValue } from "./types";

type Definition = { definition: string; type: string; multiple?: boolean };

export const KEEP_LABELS: Record<GtmKeep, string> = {
  until_confident: "Until a refresh finds a different value with high confidence",
  always: "Until I clear it",
};

function parseOverride(definition: Definition, text: string): unknown {
  const { type, multiple } = definition;
  const one = (raw: string): unknown => {
    const value = raw.trim();
    if (type === "integer" || type === "number") {
      const number = Number(value.replaceAll(",", ""));
      if (!Number.isFinite(number) || (type === "integer" && !Number.isInteger(number))) throw new Error(`Enter a ${type === "integer" ? "whole " : ""}number`);
      return number;
    }
    if (type === "boolean") {
      if (!["yes", "no", "true", "false"].includes(value.toLowerCase())) throw new Error("Enter yes or no");
      return ["yes", "true"].includes(value.toLowerCase());
    }
    return value;
  };
  if (multiple) return text.split(/[\n;]/).map((part) => part.trim()).filter(Boolean).map(one);
  return one(text);
}

function refreshed(client: ReturnType<typeof useQueryClient>, source: string) {
  void client.invalidateQueries({ queryKey: ["gtm-catalog", source] });
  void client.invalidateQueries({ queryKey: ["gtm-manual-fields", source] });
  void client.invalidateQueries({ queryKey: ["index-queue"] });
}

/** Set, keep, restore or clear an operator's value for one field.
 *
 * `status` and `value` are what the field publishes now; `manual` is the stored
 * manual value, which a confident refresh may have superseded. */
export function FieldOverride({ source, company, fieldKey, definition, keepDefault, status, value, manual, published = true }: {
  source: string; company: string; fieldKey: string; definition: Definition; keepDefault: GtmKeep;
  status?: string; value?: unknown; manual?: GtmManualValue; published?: boolean;
}) {
  const client = useQueryClient();
  const multiple = Boolean(definition.multiple);
  const [text, setText] = useState("");
  const [note, setNote] = useState(manual?.note ?? "");
  const [keep, setKeep] = useState<GtmKeep>(manual?.keep ?? keepDefault);
  const [problem, setProblem] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (override: { value: unknown; note?: string; keep?: GtmKeep } | null) => gtmApi.setGtmField(source, company, fieldKey, override),
    onSuccess: () => { setText(""); refreshed(client, source); },
  });
  const restore = useMutation({
    mutationFn: () => gtmApi.revertGtmField(source, company, fieldKey, keepDefault === "until_confident" ? keep : undefined),
    onSuccess: () => refreshed(client, source),
  });
  const outcome = manual?.outcome;
  const stored = status === "manual" || Boolean(outcome) || (!published && manual);
  const busy = save.isPending || restore.isPending;
  const error = save.error ?? restore.error;
  return <div className="gtm-field-override" data-permission="sources.manage">
    {outcome === "superseded" ? <div className="gtm-superseded" role="status">
      <p className="small">A refresh found <strong>{formatGtmValue(value)}</strong> with high confidence and replaced the manual
        value <strong>{formatGtmValue(manual?.value)}</strong>{manual?.set_at ? ` set on ${manual.set_at.slice(0, 10)}` : ""}.</p>
      <div className="button-row">
        <button type="button" className="btn btn--small" disabled={busy} onClick={() => restore.mutate()}>Restore manual value</button>
        <button type="button" className="btn btn--small btn--ghost" disabled={busy} onClick={() => save.mutate(null)}>Accept research</button>
      </div>
    </div> : null}
    {outcome === "confirmed" ? <p className="small">A refresh now confirms the manual value with its own evidence.</p> : null}
    {status === "manual" ? <p className="small muted">Kept {KEEP_LABELS[manual?.keep ?? "always"].toLowerCase()}.</p> : null}
    {!published && manual ? <p className="small">Stored: <strong>{formatGtmValue(manual.value)}</strong>. It is published with the company.</p> : null}
    <details>
      <summary>{stored ? "Change or clear the manual value" : "Set a value manually"}</summary>
      <p className="muted small">A manual value replaces research results; what research found stays visible beside it.
        {multiple ? " Separate values with semicolons or new lines." : ""}</p>
      <form onSubmit={(event) => {
        event.preventDefault();
        try {
          setProblem(null);
          save.mutate({ value: parseOverride(definition, text), keep, ...(note.trim() ? { note: note.trim() } : {}) });
        } catch (caught) {
          setProblem((caught as Error).message);
        }
      }}>
        <label className="field"><span>Value</span>
          {multiple
            ? <textarea className="text-input" rows={3} value={text} onChange={(event) => setText(event.target.value)} />
            : <input className="text-input" value={text} onChange={(event) => setText(event.target.value)} />}
        </label>
        <label className="field"><span>Note (optional)</span>
          <input className="text-input" maxLength={500} value={note} onChange={(event) => setNote(event.target.value)} />
        </label>
        {keepDefault === "until_confident" ? <label className="field"><span>Keep it</span>
          <select className="text-input" value={keep} onChange={(event) => setKeep(event.target.value as GtmKeep)}>
            {(Object.keys(KEEP_LABELS) as GtmKeep[]).map((option) => <option key={option} value={option}>{KEEP_LABELS[option]}</option>)}
          </select>
        </label> : <p className="muted small">Descriptions and lists are kept until you clear them.</p>}
        <div className="button-row">
          <button className="btn btn--small" disabled={busy || !text.trim()}>Save manual value</button>
          {stored ? <button type="button" className="btn btn--small btn--ghost" disabled={busy}
            onClick={() => save.mutate(null)}>Clear manual value</button> : null}
        </div>
      </form>
    </details>
    {problem ? <p className="error small" role="status">{problem}</p> : null}
    {error ? <p className="error small" role="status">{error.message}</p> : null}
    {save.isSuccess || restore.isSuccess ? <p className="small" role="status">
      {published ? "Saved. The company is republished from its saved pages in a moment." : "Saved. It is applied when the company is published."}</p> : null}
  </div>;
}

/** Enter values for a company research could not publish (or not fully). */
export function ManualEntry({ source, company }: { source: string; company: string }) {
  const [open, setOpen] = useState(false);
  const [fieldKey, setFieldKey] = useState("");
  const fields = useQuery({
    queryKey: ["gtm-manual-fields", source, company],
    queryFn: () => gtmApi.readGtmManualFields(source, company),
    enabled: open,
  });
  const entries = fields.data ? Object.entries(fields.data.fields) : [];
  const chosen = fields.data?.fields[fieldKey];
  const stored = fields.data?.overrides ?? {};
  return <details className="gtm-manual-entry" data-permission="sources.manage" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Enter values{Object.keys(stored).length ? ` (${Object.keys(stored).length} stored)` : ""}</summary>
    {fields.isLoading ? <p className="muted small">Loading fields…</p> : null}
    {fields.error ? <p className="error small">{fields.error.message}</p> : null}
    {Object.keys(stored).length ? <ul className="small">{Object.entries(stored).map(([key, entry]) =>
      <li key={key}><button type="button" className="gtm-evidence-link" onClick={() => setFieldKey(key)}>{key.replaceAll("_", " ")}</button>: {formatGtmValue(entry.value)}</li>)}
    </ul> : null}
    {entries.length ? <label className="field"><span>Field</span>
      <select className="text-input" value={fieldKey} onChange={(event) => setFieldKey(event.target.value)}>
        <option value="">Choose a field</option>
        {entries.map(([key]) => <option key={key} value={key}>{key.replaceAll("_", " ")}</option>)}
      </select>
    </label> : null}
    {chosen ? <>
      <p className="muted small">{chosen.definition.definition}</p>
      <FieldOverride key={fieldKey} source={source} company={company} fieldKey={fieldKey} definition={chosen.definition}
        keepDefault={chosen.keep} status={chosen.status} manual={stored[fieldKey]} published={Boolean(fields.data?.published)} />
    </> : null}
  </details>;
}
