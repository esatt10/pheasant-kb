import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, request } from "../api/client";
import { Button, Checkbox, Field, Select, serviceErrorMessage } from "../components/form";
import { choiceSays, originSays, type SessionSettings, type SettingRow } from "../session/settingsModel";
import "../session/session.css";

const PATH = "/agent/session-settings";
const KEY = ["agent-session-defaults"];

export function SessionDefaults() {
  const client = useQueryClient();
  const held = useQuery({ queryKey: KEY, queryFn: () => request<SessionSettings>(PATH), retry: false });
  const models = useQuery({ queryKey: ["models"], queryFn: api.models, staleTime: 60_000 });
  const workflows = useQuery({ queryKey: ["workflows"], queryFn: api.workflows });
  const save = useMutation({
    mutationFn: (body: { settings?: Record<string, string | null>; locked?: string[] }) =>
      request<SessionSettings>(PATH, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: (now) => {
      client.setQueryData(KEY, now);
      void client.invalidateQueries({ queryKey: ["agent-session-settings"] });
    },
  });
  const rows = held.data?.settings ?? [];
  const locked = rows.filter((row) => row.locked).map((row) => row.name);
  const offered = (row: SettingRow): { value: string; label: string }[] => {
    if (row.name === "model") return ["auto", ...(models.data?.chat ?? []).map((one) => one.id)].map((id) => ({ value: id, label: id === "auto" ? "Automatic" : (models.data?.chat.find((one) => one.id === id)?.label ?? id) }));
    if (row.name === "decision_model") return ["auto", ...(models.data?.decisions ?? []).map((one) => one.id)].map((id) => ({ value: id, label: id === "auto" ? "Automatic" : (models.data?.decisions.find((one) => one.id === id)?.label ?? id) }));
    if (row.name === "workflow") return ["auto", ...(workflows.data?.workflows ?? []).map((one) => one.name)].map((id) => ({ value: id, label: id === "auto" ? "Automatic" : id }));
    return row.choices.map((value) => ({ value, label: choiceSays(row.name, value) }));
  };
  return (
    <section className="section controls-card" aria-labelledby="session-defaults-title">
      <h2 className="section__title" id="session-defaults-title">What a session starts with</h2>
      <p className="muted small">Ask and the Agent start with these. A person can change them for one session, unless you lock them.</p>
      {held.isError ? <p className="error" role="alert">{serviceErrorMessage(held.error)}</p> : null}
      {save.isError ? <p className="error" role="alert">{serviceErrorMessage(save.error)}</p> : null}
      <div className="session-defaults">
        {rows.map((row) => {
          const choices = offered(row);
          const value = choices.some((one) => one.value === row.value) ? row.value : "auto";
          return (
            <div key={row.name} className="session-defaults__row" data-setting={row.name}>
              <Field label={row.label} hint={`${row.says} ${originSays({ ...row, origin: row.locked ? "lock" : row.origin })}.`}>
                <Select value={value} disabled={save.isPending} onChange={(event) => save.mutate({ settings: { [row.name]: event.target.value === "auto" && !row.choices.length ? null : event.target.value } })}>
                  {choices.map((one) => <option key={one.value} value={one.value}>{one.label}</option>)}
                </Select>
              </Field>
              <Checkbox
                label="Lock"
                aria-label={`Lock ${row.label}`}
                checked={row.locked}
                disabled={save.isPending}
                onChange={(event) => save.mutate({ locked: event.target.checked ? [...locked, row.name] : locked.filter((name) => name !== row.name) })}
              />
              {row.origin === "workspace" ? <Button size="small" aria-label={`Reset ${row.label}`} onClick={() => save.mutate({ settings: { [row.name]: null } })}>Reset</Button> : null}
            </div>
          );
        })}
      </div>
    </section>
  );
}
