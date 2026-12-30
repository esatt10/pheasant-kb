import { useEffect, useState } from "react";
import { PickItem, itemMark } from "../agent/OpenItem";
import { Button, Checkbox, Field, Fieldset, NumberInput, Select, Switch, TextInput, serviceErrorMessage } from "../components/form";
import { choiceLabel, isOrder, orders, originSays, readMany, readNumber, same, spanSays, valueSays, type AdminSetting } from "./settingsModel";
import { useChange, type Change } from "./useAdminSettings";
import "./settings.css";

export function SettingsList({ settings, knowledgeBase, title = "Settings", where }: {
  settings: AdminSetting[];
  knowledgeBase: string | null;
  title?: string;
  where?: (setting: AdminSetting) => string;
}) {
  const change = useChange(knowledgeBase);
  if (!settings.length) return null;
  const busy = change.isPending ? change.variables?.setting.name : undefined;
  const failed = change.isError ? change.variables?.setting.name : undefined;
  const save = (given: Change) => {
    if (given.setting.warns && weakens(given) && !window.confirm(given.setting.warns)) return;
    change.mutate(given);
  };
  return (
    <section className="section controls-card" aria-label={title}>
      <h2 className="section__title">{title}</h2>
      <ul className="settings-list">
        {settings.map((setting) => (
          <SettingRow
            key={setting.name}
            setting={setting}
            busy={busy === setting.name}
            error={failed === setting.name ? serviceErrorMessage(change.error) : null}
            where={where?.(setting)}
            onChange={(given) => save({ setting, ...given })}
          />
        ))}
      </ul>
    </section>
  );
}

function weakens({ setting, value }: Change): boolean {
  if (setting.kind === "switch") return value === false;
  return Array.isArray(value) && Array.isArray(setting.value) && value.length > setting.value.length;
}

function SettingRow({ setting, busy, error, where, onChange }: {
  setting: AdminSetting;
  busy: boolean;
  error: string | null;
  where?: string;
  onChange: (given: { value?: unknown; locked?: boolean }) => void;
}) {
  return (
    <li className="settings-list__row" data-setting={setting.name} {...itemMark("setting", setting.name)}>
      <PickItem kind="setting" id={setting.name} name={setting.label} />
      <div className="settings-list__control">
        <Control setting={setting} disabled={busy || !setting.can_change} onChange={(value) => onChange({ value })} />
      </div>
      <div className="settings-list__side">
        <span className="muted small">
          {originSays(setting)}
          {setting.can_change ? "" : `. ${setting.who} can change it`}
          {where ? `. In ${where}` : ""}
        </span>
        {setting.lockable && setting.can_change ? (
          <Checkbox label="Lock" aria-label={`Lock ${setting.label}`} checked={Boolean(setting.locked)} disabled={busy} onChange={(event) => onChange({ locked: event.target.checked })} />
        ) : null}
        {setting.changed && setting.can_change && !same(setting.value, setting.default) ? (
          <Button size="small" disabled={busy} aria-label={`Reset ${setting.label}`} onClick={() => onChange({ value: null })}>Reset</Button>
        ) : null}
      </div>
      {error ? <p className="error settings-list__error" role="alert">{error}</p> : null}
    </li>
  );
}

function Control({ setting, disabled, onChange }: { setting: AdminSetting; disabled: boolean; onChange: (value: unknown) => void }) {
  const { kind, label, says } = setting;
  if (kind === "switch") return <Field label={label} hint={says}><Switch checked={Boolean(setting.value)} disabled={disabled} onCheckedChange={onChange} /></Field>;
  if (isOrder(setting)) {
    const now = JSON.stringify(setting.value);
    return (
      <Field label={label} hint={says}>
        <Select value={now} disabled={disabled} onChange={(event) => onChange(JSON.parse(event.target.value))}>
          {orders(setting.choices).map((order) => <option key={order.join()} value={JSON.stringify(order)}>{order.map((one) => choiceLabel(setting, one)).join(", then ")}</option>)}
        </Select>
      </Field>
    );
  }
  if (kind === "choice") {
    const now = String(setting.value ?? "");
    const offered = setting.choices.includes(now) || !now ? setting.choices : [now, ...setting.choices];
    return (
      <Field label={label} hint={says}>
        <Select value={now} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
          {now ? null : <option value="">Not set</option>}
          {offered.map((one) => <option key={one} value={one}>{choiceLabel(setting, one)}</option>)}
        </Select>
      </Field>
    );
  }
  if (kind === "many" && setting.choices.length) {
    const held = Array.isArray(setting.value) ? (setting.value as string[]) : [];
    return (
      <Fieldset legend={label}>
        <p className="muted small">{says}</p>
        <div className="settings-list__many">
          {setting.choices.map((one) => (
            <Checkbox key={one} label={choiceLabel(setting, one)} checked={held.includes(one)} disabled={disabled} onChange={(event) => onChange(setting.choices.filter((other) => (other === one ? event.target.checked : held.includes(other))))} />
          ))}
        </div>
      </Fieldset>
    );
  }
  if (kind === "object") return <p className="settings-list__shown"><strong>{label}</strong><span className="muted small">{says}</span><span>{valueSays(setting, setting.value)}</span></p>;
  return <Typed key={JSON.stringify(setting.value)} setting={setting} disabled={disabled} onChange={onChange} />;
}

function Typed({ setting, disabled, onChange }: { setting: AdminSetting; disabled: boolean; onChange: (value: unknown) => void }) {
  const shown = Array.isArray(setting.value) ? setting.value.join(", ") : String(setting.value ?? "");
  const [text, setText] = useState(shown);
  useEffect(() => setText(shown), [shown]);
  const number = setting.kind === "number";
  const read = number ? readNumber(text) : setting.kind === "many" ? readMany(setting, text) : text.trim() || null;
  const changed = text.trim() !== shown;
  const span = setting.unit === "seconds" && typeof read === "number" ? spanSays(read) : "";
  const hint = `${setting.says}${span ? ` ${read} seconds is ${span}.` : ""}`;
  const Input = number ? NumberInput : TextInput;
  return (
    <form className="settings-list__typed" onSubmit={(event) => { event.preventDefault(); if (changed && read !== undefined) onChange(read); }}>
      <Field label={setting.unit ? `${setting.label} (${setting.unit})` : setting.label} hint={hint} error={read === undefined ? "Type a number." : undefined}>
        <Input value={text} disabled={disabled} {...(number ? { step: "any", inputMode: "decimal" as const } : {})} onChange={(event) => setText(event.target.value)} />
      </Field>
      {changed ? <Button type="submit" size="small" variant="primary" disabled={disabled || read === undefined}>Save</Button> : null}
    </form>
  );
}
