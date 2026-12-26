import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Checkbox, Field, Select, Switch, TextArea, TextInput } from "@pheasant/ui/components/form";
import { CopyLine } from "@pheasant/ui/components/CopyLine";
import { historyApi } from "./api";
import { EXPORT_STEPS, age, headline, plural, productState } from "./model";
import { Failure, ForgetBox, useRefresh } from "./parts";
import { SuggestionCard } from "./SuggestionCard";
import type { Import, Product, Products, Settings } from "./types";

export function ProductsView({ held, forgetting }: { held: Products; forgetting: boolean }) {
  const client = useQueryClient();
  const refresh = useRefresh();
  const [doing, setDoing] = useState<"leave" | "forget" | null>(forgetting ? "forget" : null);
  const save = useMutation({
    mutationFn: (patch: Partial<Settings>) => historyApi.settings(patch),
    onSuccess: (settings) => {
      client.setQueryData<Products>(["ai-history", "products"], (now) => (now ? { ...now, settings } : now));
      void refresh();
    },
  });
  const any = held.products.some((product) => product.on || product.conversations > 0);
  const channels = useQuery({ queryKey: ["ai-history", "channels", {}], queryFn: () => historyApi.channels(), enabled: any });
  const { settings } = held;
  return (
    <section aria-label="Products">
      <div className="aih-title">
        <h2>{headline(held)}</h2>
        {any ? (
          <>
            <Button size="small" pending={save.isPending} onClick={() => save.mutate({ paused: !settings.paused })}>
              {settings.paused ? "Resume" : "Pause everything"}
            </Button>
            <Button size="small" onClick={() => setDoing(doing === "leave" ? null : "leave")}>Leave out…</Button>
            <Button size="small" variant="danger" onClick={() => setDoing(doing === "forget" ? null : "forget")}>Forget…</Button>
          </>
        ) : null}
      </div>
      <Failure error={save.error} fallback="That setting was not saved." />
      {doing === "leave" ? <LeaveOut settings={settings} pending={save.isPending} onSave={(patch) => save.mutate(patch, { onSuccess: () => setDoing(null) })} onCancel={() => setDoing(null)} /> : null}
      {doing === "forget" ? <ForgetPicker products={held.products} onClose={() => setDoing(null)} /> : null}
      <ul className="aih-rows">
        {held.products.map((product) => (
          <ProductRow key={product.id} product={product} pending={save.isPending} onSave={(patch) => save.mutate(patch)} />
        ))}
      </ul>
      {(channels.data?.suggestions ?? []).map((item) => <SuggestionCard key={item.id} suggestion={item} />)}
      {any ? <Imports /> : null}
      {any ? <More settings={settings} pending={save.isPending} onSave={(patch) => save.mutate(patch)} /> : null}
    </section>
  );
}

function ProductRow({ product, pending, onSave }: { product: Product; pending: boolean; onSave: (patch: Partial<Settings>) => void }) {
  const [help, setHelp] = useState(false);
  const live = product.way === "live";
  const unread = Object.keys(product.unread_fields);
  return (
    <li className="aih-row aih-row--stack">
      <div className="aih-product">
        <div>
          <b>{product.name}</b> <span className={`pill${product.gap || product.import_due ? " pill--warn" : product.state === "on" ? " pill--accent" : ""}`}>{productState(product)}</span>
          <p className="small muted">
            {live ? "Arrives by itself" : "Arrives when you add an export"}
            {product.conversations > 0 ? ` · ${plural(product.conversations, "conversation")}` : ""}
            {product.id === "gemini" ? " · conversations are grouped by a guess" : ""}
          </p>
          {product.gap_says ? <p className="aih-warn">{product.gap_says}</p> : null}
          {product.import_due ? <p className="aih-warn">It’s time for a new export.</p> : null}
          {unread.length > 0 ? <p className="small muted">Fields I don’t know: {unread.slice(0, 5).join(", ")}</p> : null}
        </div>
        <div className="aih-product__side">
          <span className="aih-row__age">{product.newest_at ? age(product.newest_at, Date.now()) : product.on ? "Nothing yet" : ""}</span>
          <Switch label={`Keep ${product.name}`} checked={product.on} disabled={pending} onCheckedChange={(on) => onSave({ products: { [product.id]: on } })} />
        </div>
      </div>
      {product.on ? (
        <div className="aih-actions">
          <Button size="small" aria-expanded={help} onClick={() => setHelp(!help)}>Show me how</Button>
          {!live ? (
            <Button size="small" onClick={() => onSave({ reminders: { [product.id]: product.remind_every_days ? null : 30 } })}>
              {product.remind_every_days ? "Stop reminding me" : "Remind me monthly"}
            </Button>
          ) : null}
        </div>
      ) : null}
      {help ? <HowTo product={product} /> : null}
    </li>
  );
}

function HowTo({ product }: { product: Product }) {
  if (product.way === "import") {
    return (
      <p className="aih-help">
        {EXPORT_STEPS[product.id]} Then add the file under Add an export, below. You see the counts before anything is stored.
      </p>
    );
  }
  if (product.id === "cowork") {
    return <p className="aih-help">In Claude’s desktop app, open Customize, Plugins, and add the pheasant plugin. Then run the command for coding agents on this computer once, so the plugin knows your address and key.</p>;
  }
  return (
    <div className="aih-help">
      <p>On the computer where you use {product.name}, run this once. It shows what it would add and asks first.</p>
      <CopyLine command="pheasant capture agents" />
      {product.id === "codex" ? <p>Codex then asks you to trust the hook: open <code>/hooks</code> in Codex and approve it.</p> : null}
    </div>
  );
}

function LeaveOut({ settings, pending, onSave, onCancel }: { settings: Settings; pending: boolean; onSave: (patch: Partial<Settings>) => void; onCancel: () => void }) {
  const [out, setOut] = useState(settings.left_out.join("\n"));
  const [shared, setShared] = useState(settings.other_people.join("\n"));
  const lines = (text: string) => text.split("\n").map((line) => line.trim()).filter(Boolean);
  return (
    <div className="aih-card">
      <Field label="Projects and repositories to leave out, one per line" hint="What is already kept stays until you forget it.">
        <TextArea rows={3} value={out} onChange={(event) => setOut(event.target.value)} />
      </Field>
      <Field label="Shared projects to keep, one per line" hint="Chats where other people write are left out unless you name them here.">
        <TextArea rows={2} value={shared} onChange={(event) => setShared(event.target.value)} />
      </Field>
      <div className="aih-actions">
        <Button size="small" variant="primary" pending={pending} onClick={() => onSave({ left_out: lines(out), other_people: lines(shared) })}>Save</Button>
        <Button size="small" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

function ForgetPicker({ products, onClose }: { products: Product[]; onClose: () => void }) {
  const [what, setWhat] = useState("");
  const kept = products.filter((product) => product.conversations > 0);
  const chosen = kept.find((product) => product.id === what);
  return (
    <div className="aih-card">
      <Field label="Forget what?" hint="To forget one conversation or channel, open it and press Forget there.">
        <Select value={what} onChange={(event) => setWhat(event.target.value)}>
          <option value="">Choose</option>
          {kept.map((product) => <option key={product.id} value={product.id}>Everything from {product.name}</option>)}
          <option value="*">All of my AI history</option>
        </Select>
      </Field>
      {what ? (
        <ForgetBox key={what} filters={what === "*" ? {} : { product: what }} everything={what === "*"}
          what={chosen ? `everything from ${chosen.name}` : "all of your AI history"} onCancel={onClose} onDone={onClose} />
      ) : (
        <Button size="small" onClick={onClose}>Close</Button>
      )}
    </div>
  );
}

function Imports() {
  const refresh = useRefresh();
  const [names, setNames] = useState<Record<string, boolean>>({});
  const found = useQuery({
    queryKey: ["ai-history", "imports"],
    queryFn: historyApi.imports,
    refetchInterval: (query) => (query.state.data?.imports.some((item) => item.state === "storing") ? 2000 : false),
  });
  const send = useMutation({ mutationFn: (file: File) => historyApi.sendExport(file, null), onSuccess: refresh });
  const store = useMutation({ mutationFn: (item: Import) => historyApi.storeImport(item.id, names[item.id] ?? false), onSuccess: refresh });
  const discard = useMutation({ mutationFn: (id: string) => historyApi.discardImport(id), onSuccess: refresh });
  return (
    <section className="aih-section" aria-label="Add an export">
      <h2 className="aih-day">Add an export</h2>
      <p className="small muted">
        The ZIP or JSON from ChatGPT, Claude or Google Takeout, or a copy of your AI history you took out before.
      </p>
      <label className="btn btn--small aih-file">
        {send.isPending ? "Reading the file…" : "Choose a file"}
        <TextInput
          plain
          type="file"
          accept=".zip,.json,.html"
          disabled={send.isPending}
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) send.mutate(file);
          }}
        />
      </label>
      <Failure error={send.error ?? store.error ?? discard.error} fallback="The export could not be read." />
      <ul className="aih-rows" aria-live="polite">
        {(found.data?.imports ?? []).map((item) => {
          const changed = item.counts.names_changed ?? [];
          return (
            <li key={item.id} className="aih-row aih-row--stack">
              <div>
                <b>{item.name || item.product_name}</b>
                <p className={item.state === "held" || item.state === "failed" ? "aih-warn" : "small muted"}>{item.says}</p>
              </div>
              {item.state === "preview" && changed.length > 0 ? (
                <details>
                  <summary>{plural(item.counts.names_changed_count ?? changed.length, "name")} differ from the ones here</summary>
                  <ul>{changed.slice(0, 20).map((name) => <li key={`${name.kind}${name.in_file}${name.here}`}>{name.here} is “{name.in_file}” in the file</li>)}</ul>
                  <Checkbox label="Take the names in the file" checked={names[item.id] ?? false} onChange={({ target: { checked: on } }) => setNames({ ...names, [item.id]: on })} />
                </details>
              ) : null}
              {item.state === "preview" || item.state === "failed" ? (
                <div className="aih-actions">
                  <Button size="small" variant="primary" pending={store.isPending} onClick={() => store.mutate(item)}>Store them</Button>
                  <Button size="small" onClick={() => discard.mutate(item.id)}>Throw away</Button>
                </div>
              ) : null}
              {item.state === "held" ? <Button size="small" onClick={() => discard.mutate(item.id)}>Throw away</Button> : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function More({ settings, pending, onSave }: { settings: Settings; pending: boolean; onSave: (patch: Partial<Settings>) => void }) {
  const [folder, setFolder] = useState(settings.bundle_folder ?? "");
  const takeOut = useMutation({ mutationFn: historyApi.takeOut });
  const address = settings.agent_card ? `${window.location.origin}${settings.agent_card}` : null;
  return (
    <section className="aih-section" aria-label="Copies and agents">
      <h2 className="aih-day">Your copy</h2>
      <p className="small muted">Everything as one folder of open files (OKF 0.3, with ATIF 2.0 turns). Add the ZIP above to bring it back.</p>
      <div className="aih-actions">
        <Button size="small" pending={takeOut.isPending} onClick={() => takeOut.mutate()}>Take everything out</Button>
      </div>
      <Failure error={takeOut.error} fallback="The copy could not be made." />
      <form
        className="aih-form"
        onSubmit={(event) => {
          event.preventDefault();
          onSave({ bundle_folder: folder.trim() || null });
        }}
      >
        <label className="aih-form__field">
          <span className="small">Also keep a nightly copy on the server, in a folder named</span>
          <TextInput value={folder} placeholder="Off" onChange={(event) => setFolder(event.target.value)} />
        </label>
        <Button type="submit" size="small" pending={pending} disabled={(settings.bundle_folder ?? "") === folder.trim()}>Save</Button>
      </form>
      <h2 className="aih-day">Your agents</h2>
      <Switch label="An A2A address only your own signed-in agents can use" checked={settings.agent_address} disabled={pending} onCheckedChange={(on) => onSave({ agent_address: on })} />
      <p className="small muted">It only reads. Everyone else gets “not found”. Switching it off ends its running tasks.</p>
      {address ? <CopyLine command={address} /> : null}
      <h2 className="aih-day">What is kept</h2>
      <Switch label="Full output of tools" checked={settings.tool_output} disabled={pending} onCheckedChange={(on) => onSave({ tool_output: on })} />
      <p className="small muted">Off keeps the names of tools, what they touched and whether they worked. Private file contents show up most in full output.</p>
      <Field label="How long conversations stay">
        <Select value={settings.retention_days ?? ""} disabled={pending} onChange={(event) => onSave({ retention_days: event.target.value ? Number(event.target.value) : null })}>
          <option value="">Until I delete them</option>
          <option value="90">90 days after the last line</option>
          <option value="365">12 months after the last line</option>
          {settings.retention_days && ![90, 365].includes(settings.retention_days) ? <option value={settings.retention_days}>{settings.retention_days} days</option> : null}
        </Select>
      </Field>
    </section>
  );
}
