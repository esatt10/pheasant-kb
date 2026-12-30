import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PLATFORM_LABEL, workplaceApi } from "./api";
import type { Platform, WorkplaceSettings } from "./api";
import { PickItem, itemMark } from "@pheasant/ui/agent/OpenItem";
import { Button, Checkbox, Select, TextInput } from "@pheasant/ui/components/form";

const yes = (flag: boolean) => (flag ? "set" : "missing");

export function SettingsPanel() {
  const client = useQueryClient();
  const status = useQuery({ queryKey: ["workplace-status"], queryFn: workplaceApi.status });
  const bindings = useQuery({ queryKey: ["workplace-bindings"], queryFn: workplaceApi.bindings });
  const links = useQuery({ queryKey: ["workplace-links", "everyone"], queryFn: () => workplaceApi.links(true) });
  const [draft, setDraft] = useState<WorkplaceSettings | null>(null);
  useEffect(() => { if (status.data && !draft) setDraft(status.data.settings); }, [status.data, draft]);
  const refresh = () => {
    client.invalidateQueries({ queryKey: ["workplace-status"] });
    client.invalidateQueries({ queryKey: ["workplace-bindings"] });
    client.invalidateQueries({ queryKey: ["workplace-links"] });
  };
  const save = useMutation({ mutationFn: () => workplaceApi.saveSettings(draft!), onSuccess: refresh });
  const [platform, setPlatform] = useState<Platform>("slack");
  const [channel, setChannel] = useState("");
  const [label, setLabel] = useState("");
  const [sources, setSources] = useState("");
  const bind = useMutation({
    mutationFn: () => workplaceApi.bind({
      platform, channel_id: channel.trim(), label: label.trim() || undefined,
      sources: sources.split(",").map((s) => s.trim()).filter(Boolean),
    }),
    onSuccess: () => { setChannel(""); setLabel(""); setSources(""); refresh(); },
  });
  const unbind = useMutation({ mutationFn: (key: { platform: Platform; channel: string }) => workplaceApi.unbind(key.platform, key.channel), onSuccess: refresh });
  const unlink = useMutation({ mutationFn: workplaceApi.unlink, onSuccess: refresh });

  if (status.isLoading) return <p className="muted">Loading…</p>;
  if (status.error) return <p className="error">{(status.error as Error).message}</p>;
  const s = status.data!;
  return (
    <div className="wp-admin">
      <section className="card">
        <h2 className="section__title">Apps</h2>
        <p>
          Slack: signing secret {yes(s.slack.configured.signing_secret)}, bot token {yes(s.slack.configured.bot_token)}.
          Events URL <code>{s.slack.events_url}</code>
        </p>
        <p>
          Teams: app id {yes(s.teams.configured.app_id)}, app password {yes(s.teams.configured.app_password)}.
          Messaging endpoint <code>{s.teams.messaging_url}</code>
        </p>
        <p className="muted small">
          Credentials are read from the region's environment (PHEASANT_SLACK_SIGNING_SECRET, PHEASANT_SLACK_BOT_TOKEN,
          PHEASANT_TEAMS_APP_ID, PHEASANT_TEAMS_APP_PASSWORD), so they never pass through this page.
        </p>
      </section>
      {draft ? (
        <section className="card">
          <h2 className="section__title">Choices</h2>
          <label className="field">Public address of this region (used in links the bot sends)
            <TextInput className="mono" value={draft.public_url} placeholder="https://pheasant.example.com"
              onChange={(e) => setDraft({ ...draft, public_url: e.target.value })} />
          </label>
          <label className="field">A channel nobody bound
            <Select value={draft.unbound_channels}
              onChange={(e) => setDraft({ ...draft, unbound_channels: e.target.value as WorkplaceSettings["unbound_channels"] })}>
              <option value="refuse">is refused</option>
              <option value="allow">answers from every source the person may read</option>
            </Select>
          </label>
          <label className="wp-check">
            <Checkbox checked={draft.direct_messages}
              onChange={(e) => setDraft({ ...draft, direct_messages: e.target.checked })} /> Answer direct messages
          </label>
          <label className="field">Source a saved thread goes to when its channel names none
            <TextInput className="mono" value={draft.save_source}
              onChange={(e) => setDraft({ ...draft, save_source: e.target.value })} />
          </label>
          {save.error ? <p className="error">{(save.error as Error).message}</p> : null}
          <Button variant="primary" size="small" disabled={save.isPending} onClick={() => save.mutate()}>Save</Button>
        </section>
      ) : null}
      <section className="card">
        <h2 className="section__title">Channels</h2>
        <p className="muted small">A bound channel answers only from the sources listed; leave sources empty for every source.</p>
        <ul className="wp-recent">
          {bindings.data?.bindings.map((b) => (
            <li key={`${b.platform}:${b.channel_id}`} {...itemMark("channel", b.channel_id)}>
              <PickItem kind="channel" id={b.channel_id} name={b.label || b.channel_id} />
              <strong>{b.label || b.channel_id}</strong>{" "}
              <span className="muted small">{PLATFORM_LABEL[b.platform]} · <code>{b.channel_id}</code> · {b.sources.length ? b.sources.join(", ") : "every source"}</span>{" "}
              <Button variant="ghost" size="small" onClick={() => unbind.mutate({ platform: b.platform, channel: b.channel_id })}>Unbind</Button>
            </li>
          ))}
        </ul>
        <div className="wp-quiet">
          <Select compact aria-label="Platform" value={platform} onChange={(e) => setPlatform(e.target.value as Platform)}>
            <option value="slack">Slack</option>
            <option value="teams">Teams</option>
          </Select>
          <TextInput compact aria-label="Channel id" className="mono" placeholder="Channel id" value={channel} onChange={(e) => setChannel(e.target.value)} />
          <TextInput compact aria-label="Name" placeholder="Name" value={label} onChange={(e) => setLabel(e.target.value)} />
          <TextInput compact aria-label="Sources, comma separated" placeholder="Sources, comma separated" value={sources} onChange={(e) => setSources(e.target.value)} />
          <Button variant="primary" size="small" disabled={!channel.trim() || bind.isPending} onClick={() => bind.mutate()}>Bind</Button>
        </div>
        {bind.error ? <p className="error">{(bind.error as Error).message}</p> : null}
      </section>
      <section className="card">
        <h2 className="section__title">Linked accounts</h2>
        {links.data && !links.data.links.length ? <p className="muted small">Nobody has linked an account yet.</p> : null}
        <ul className="wp-recent">
          {links.data?.links.map((link) => (
            <li key={`${link.platform}:${link.team_id}:${link.user_id}`}>
              <strong>{link.user_name || link.user_id}</strong>{" "}
              <span className="muted small">{PLATFORM_LABEL[link.platform]} · acts as {link.principal} · since {link.created_at}</span>{" "}
              <Button variant="danger" size="small" onClick={() => unlink.mutate(link)}>Unlink</Button>
            </li>
          ))}
        </ul>
        {unlink.error ? <p className="error">{(unlink.error as Error).message}</p> : null}
      </section>
    </div>
  );
}
