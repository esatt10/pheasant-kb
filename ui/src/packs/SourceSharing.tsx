import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { getActiveKnowledgeBase } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { packs, type SharingChoice, type SourcePart, type SourceShare } from "../api/packs";
import { Button, Field, Select, TextInput } from "../components/form";
import { nextLine, shareSummary } from "./words";
import "./packs.css";

export function SourceSharing({ source, readOnly }: { source: string; readOnly: boolean }) {
  const queryClient = useQueryClient();
  const active = getActiveKnowledgeBase();
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false, staleTime: 30_000, enabled: !active });
  const kb = active || list.data?.configured || "";
  const key = ["portability", kb];
  const held = useQuery({ queryKey: key, queryFn: () => packs.portability(kb), enabled: Boolean(kb), retry: false, staleTime: 30_000 });
  const settle = { onSuccess: () => queryClient.invalidateQueries({ queryKey: key }) };
  const change = useMutation({
    mutationFn: (wanted: { pack?: SharingChoice; serve?: SharingChoice }) => packs.share(kb, source, wanted),
    ...settle,
  });
  const part = held.data?.parts.find((entry) => entry.source === source);
  if (!part) return null;
  return (
    <div className="packs source-sharing">
      <details className="small">
        <summary>{shareSummary(part.sharing)}</summary>
        <Choice label="May leave in a pack" share={part.sharing.pack} disabled={readOnly || change.isPending} onChange={(pack) => change.mutate({ pack })} />
        <Choice label="May be served to another company" share={part.sharing.serve} disabled={readOnly || change.isPending} onChange={(serve) => change.mutate({ serve })} />
        {change.isError ? <p className="error" role="alert">{(change.error as Error).message}</p> : null}
      </details>
      {part.copy && !readOnly ? <PackedCopy kb={kb} source={source} copy={part.copy} onSettled={settle.onSuccess} /> : null}
    </div>
  );
}

function Choice({ label, share, disabled, onChange }: { label: string; share: SourceShare; disabled: boolean; onChange: (value: SharingChoice) => void }) {
  return (
    <Field label={label} hint={`${share.allowed ? "Yes" : "No"}: ${share.reason}`}>
      <Select data-permission="sources.manage" disabled={disabled || !share.changeable} value={share.setting} onChange={(event) => onChange(event.target.value as SharingChoice)}>
        <option value="auto">Automatic</option>
        <option value="yes">Yes</option>
        <option value="no">No</option>
      </Select>
    </Field>
  );
}

function PackedCopy({ kb, source, copy, onSettled }: { kb: string; source: string; copy: NonNullable<SourcePart["copy"]>; onSettled: () => void }) {
  const [place, setPlace] = useState("");
  const attach = useMutation({ mutationFn: () => packs.attach(kb, source, place), onSuccess: onSettled });
  const confirm = useMutation({ mutationFn: () => packs.confirm(kb, source), onSuccess: onSettled });
  const failure = [attach, confirm].find((step) => step.isError)?.error as Error | undefined;
  return (
    <div className="small">
      <p>
        <span className="pill">From a pack · {copy.status}</span> {nextLine(copy.next)}
      </p>
      {copy.status === "needs review" ? (
        <Button size="small" variant="danger" data-permission="sources.manage" pending={confirm.isPending} onClick={() => confirm.mutate()}>
          Remove the missing documents
        </Button>
      ) : null}
      {copy.status === "detached" || copy.status === "needs review" ? (
        <Field label="Folder or web address here">
          <span className="packs__choice">
            <TextInput compact value={place} aria-label={`Folder or web address for ${source}`} onChange={(event) => setPlace(event.target.value)} />
            <Button size="small" data-permission="sources.manage" disabled={!place.trim()} pending={attach.isPending} onClick={() => attach.mutate()}>Attach</Button>
          </span>
        </Field>
      ) : null}
      {failure ? <p className="error" role="alert">{failure.message}</p> : null}
    </div>
  );
}
