import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Button,
  Field,
  Fieldset,
  NumberInput,
  Switch,
  TextArea,
  serviceErrorMessage,
} from "@pheasant/ui/components/form";
import { captureApi } from "./api";
import { COLLECTOR_LABELS, PRESET_LABELS, linesToList, listToLines, withPreset } from "./model";
import type { TrailSettings as Settings } from "./types";

export const TRAIL_SETTINGS_KEY = ["trail-settings"];

export function useTrailSettings() {
  return useQuery({ queryKey: TRAIL_SETTINGS_KEY, queryFn: captureApi.trailSettings, retry: false });
}

export function TrailSettings() {
  const settings = useTrailSettings();
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: (patch: Partial<Settings>) => captureApi.putTrailSettings(patch),
    onSuccess: (next) => queryClient.setQueryData(TRAIL_SETTINGS_KEY, next),
  });
  const wipe = useMutation({
    mutationFn: () => captureApi.forgetTrail({ all: true }),
    onSuccess: () => {
      setConfirmWipe(false);
      void queryClient.invalidateQueries({ queryKey: ["trail-sessions"] });
    },
  });
  const exported = useMutation({
    mutationFn: async () => {
      const trail = await captureApi.trail(500);
      const url = URL.createObjectURL(new Blob([JSON.stringify(trail, null, 2)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "pheasant-trail.json";
      link.click();
      URL.revokeObjectURL(url);
    },
  });
  const [folders, setFolders] = useState("");
  const [neverCollect, setNeverCollect] = useState("");
  const [retention, setRetention] = useState<number | null>(null);
  const [confirmWipe, setConfirmWipe] = useState(false);
  const current = settings.data;
  useEffect(() => {
    if (!current) return;
    setFolders(listToLines(current.folders));
    setNeverCollect(listToLines(current.never_collect));
    setRetention(current.retention_days);
  }, [current]);
  if (settings.isLoading) return <p className="muted">Loading…</p>;
  if (settings.isError || !current) {
    return <p className="error">{serviceErrorMessage(settings.error, "Trail settings could not be loaded.")}</p>;
  }
  const failure = save.isError ? serviceErrorMessage(save.error, "The setting was not saved.") : null;
  return (
    <section className="trail-settings" aria-label="Passive collection">
      <h2>Passive collection</h2>
      <p className="small muted">Every collector is off until you switch it on. Changes are recorded in the audit log.</p>
      {failure ? <p className="error">{failure}</p> : null}
      <Fieldset legend="Collectors">
        {Object.entries(COLLECTOR_LABELS).map(([key, label]) => (
          <Switch
            key={key}
            label={label}
            checked={Boolean(current.collectors[key])}
            onCheckedChange={(on) => save.mutate({ collectors: { ...current.collectors, [key]: on } })}
          />
        ))}
      </Fieldset>
      <Fieldset legend="Pause">
        <Switch
          label="Pause collection"
          checked={current.paused}
          onCheckedChange={(paused) => save.mutate({ paused })}
        />
      </Fieldset>
      <Fieldset legend="Never collect">
        {Object.entries(PRESET_LABELS).map(([key, label]) => (
          <Switch
            key={key}
            label={label}
            checked={current.presets.includes(key)}
            onCheckedChange={(on) => save.mutate({ presets: withPreset(current.presets, key, on) })}
          />
        ))}
        <Field label="Sites to never collect, one per line">
          <TextArea rows={3} value={neverCollect} onChange={(event) => setNeverCollect(event.target.value)} />
        </Field>
        <Button size="small" onClick={() => save.mutate({ never_collect: linesToList(neverCollect) })}>
          Save never-collect sites
        </Button>
      </Fieldset>
      <Fieldset legend="Folders">
        <Field label="Work folders, one per line">
          <TextArea rows={3} value={folders} onChange={(event) => setFolders(event.target.value)} />
        </Field>
        <Button size="small" onClick={() => save.mutate({ folders: linesToList(folders) })}>
          Save folders
        </Button>
      </Fieldset>
      <Fieldset legend="Retention">
        <Field label="Keep trail for days">
          <NumberInput
            min={1}
            max={365}
            value={retention ?? ""}
            onValueChange={(value) => setRetention(value)}
          />
        </Field>
        <Button
          size="small"
          disabled={retention === null || retention < 1 || retention > 365}
          onClick={() => retention !== null && save.mutate({ retention_days: retention })}
        >
          Save retention
        </Button>
      </Fieldset>
      <Fieldset legend="Your data">
        <div className="trail-settings__actions">
          <Button size="small" pending={exported.isPending} onClick={() => exported.mutate()}>
            Export my trail
          </Button>
          {confirmWipe ? (
            <>
              <span className="small">Delete every trail item? This cannot be undone.</span>
              <Button size="small" variant="danger" pending={wipe.isPending} onClick={() => wipe.mutate()}>
                Yes, wipe my trail
              </Button>
              <Button size="small" variant="ghost" onClick={() => setConfirmWipe(false)}>
                Keep it
              </Button>
            </>
          ) : (
            <Button size="small" variant="danger" onClick={() => setConfirmWipe(true)}>
              Wipe my trail
            </Button>
          )}
        </div>
        {exported.isError ? <p className="error">{serviceErrorMessage(exported.error, "The export failed.")}</p> : null}
        {wipe.isError ? <p className="error">{serviceErrorMessage(wipe.error, "The trail was not wiped.")}</p> : null}
      </Fieldset>
    </section>
  );
}
