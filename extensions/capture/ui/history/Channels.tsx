import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Button, Checkbox, serviceErrorMessage } from "@pheasant/ui/components/form";
import { CopyLine } from "@pheasant/ui/components/CopyLine";
import { historyApi, type Edit } from "./api";
import { age, plural } from "./model";
import { Failure, ForgetBox, NameForm, PickForm, useRefresh } from "./parts";
import { SuggestionCard } from "./SuggestionCard";
import { TopicRow } from "./Topics";
import type { Channel } from "./types";

export function Channels() {
  const [params, setParams] = useSearchParams();
  const found = useQuery({ queryKey: ["ai-history", "channels", {}], queryFn: () => historyApi.channels() });
  const items = found.data?.items ?? [];
  const chosen = items.find((item) => item.id === params.get("channel"));
  if (found.isLoading) return <p className="muted">Loading…</p>;
  if (found.isError) return <p className="error">{serviceErrorMessage(found.error, "Channels could not be loaded.")}</p>;
  if (chosen) return <ChannelPage channel={chosen} others={items.filter((item) => item.id !== chosen.id)} onBack={() => setParams({})} />;
  const now = Date.now();
  return (
    <section aria-label="Channels">
      <p className="muted">{plural(items.length, "channel")}. Each project, GPT, Gem or repository starts as its own.</p>
      {(found.data?.suggestions ?? []).map((item) => <SuggestionCard key={item.id} suggestion={item} />)}
      <ul className="aih-rows">
        {items.map((item) => (
          <li key={item.id} className="aih-row">
            <div>
              <Link to={`/ai-history/channels?channel=${encodeURIComponent(item.id)}`}>{item.name}</Link>
              <p className="small muted">
                {[...new Set(item.groups.map((group) => group.product_name))].join(", ")} · {plural(item.conversations, "conversation")}
                {item.groups.some((group) => group.guessed) ? " · grouping is a guess" : ""}
              </p>
            </div>
            <span className="aih-row__age">{age(item.newest_at, now)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ChannelPage({ channel, others, onBack }: { channel: Channel; others: Channel[]; onBack: () => void }) {
  const refresh = useRefresh();
  const [doing, setDoing] = useState<"rename" | "join" | "split" | "forget" | null>(null);
  const [leaving, setLeaving] = useState<string[]>([]);
  const topics = useQuery({
    queryKey: ["ai-history", "topics", { channel: channel.id }],
    queryFn: () => historyApi.topics({ channel: channel.id }),
  });
  const everyTopic = useQuery({ queryKey: ["ai-history", "topics", {}], queryFn: () => historyApi.topics() });
  const edit = useMutation({
    mutationFn: ({ id, ...body }: Edit & { id: string }) => historyApi.edit("channels", id, body),
    onSuccess: async (_answer, sent) => {
      setDoing(null);
      setLeaving([]);
      await refresh();
      if (sent.action === "join" && sent.id === channel.id) onBack();
    },
  });
  const now = Date.now();
  return (
    <section aria-label={channel.name}>
      <Button size="small" variant="ghost" onClick={onBack}>‹ All channels</Button>
      <div className="aih-title">
        <h2>{channel.name}</h2>
        <Button size="small" onClick={() => setDoing("rename")}>Rename</Button>
        <Link className="btn btn--small" to={`/ai-history?channel=${encodeURIComponent(channel.id)}`}>Open in the timeline</Link>
      </div>
      {channel.also_known_as.length > 0 ? <p className="small muted">Also known as {channel.also_known_as.join(", ")}</p> : null}
      {doing === "rename" ? (
        <NameForm label="New name" name={channel.name} action="Save name" pending={edit.isPending} onCancel={() => setDoing(null)}
          onSave={(name) => edit.mutate({ id: channel.id, action: "rename", revision: channel.revision, name })} />
      ) : null}
      <Failure error={edit.error} fallback="That change was not saved." />
      <div className="aih-two">
        <div>
          <h3>Joined from</h3>
          <ul className="aih-rows">
            {channel.groups.map((group) => (
              <li key={group.id} className="aih-row">
                <div>
                  {doing === "split" ? (
                    <Checkbox
                      label={group.product_name}
                      checked={leaving.includes(group.id)}
                      onChange={({ target: { checked: on } }) => setLeaving(on ? [...leaving, group.id] : leaving.filter((id) => id !== group.id))}
                    />
                  ) : (
                    <b>{group.product_name}</b>
                  )}
                  <p className="small muted">
                    {group.kind_name} {group.name}
                    {group.guessed ? " · guessed from the time, not named by the product" : ""} · {age(group.newest_at, now)}
                  </p>
                </div>
                <span className="aih-row__age">{plural(group.conversations, "conversation")}</span>
              </li>
            ))}
          </ul>
          {doing === "join" ? (
            <PickForm label="Join which channel into this one?" options={others} action="Join" pending={edit.isPending} onCancel={() => setDoing(null)}
              onPick={(id) => {
                const other = others.find((item) => item.id === id);
                if (other) edit.mutate({ id, action: "join", revision: other.revision, into: channel.id });
              }} />
          ) : null}
          {doing === "split" ? (
            <NameForm label="Tick what leaves, then name its new channel" name="" action="Take out" pending={edit.isPending}
              onCancel={() => { setDoing(null); setLeaving([]); }}
              onSave={(name) => leaving.length > 0 && edit.mutate({ id: channel.id, action: "split", revision: channel.revision, name, groups: leaving })} />
          ) : null}
          <div className="aih-actions">
            <Button size="small" disabled={others.length === 0} onClick={() => setDoing("join")}>Join another</Button>
            <Button size="small" disabled={channel.groups.length < 2} onClick={() => setDoing("split")}>Take one out</Button>
            <Button size="small" variant="danger" onClick={() => setDoing("forget")}>Forget…</Button>
          </div>
          {doing === "forget" ? (
            <ForgetBox filters={{ channel: channel.id }} what={`everything in ${channel.name}`} onCancel={() => setDoing(null)} onDone={onBack} />
          ) : null}
        </div>
        <div>
          <h3>Topics</h3>
          {topics.data?.items.length === 0 ? <p className="small muted">None yet. New ones are suggested once a day.</p> : null}
          <ul className="aih-rows">
            {(topics.data?.items ?? []).map((topic) => (
              <TopicRow key={topic.id} topic={topic} others={(everyTopic.data?.items ?? []).filter((item) => item.id !== topic.id)} />
            ))}
          </ul>
          <h3>Ask about it</h3>
          <p className="small muted">Paste this in Ask and add your question:</p>
          <CopyLine command={`@history in "${channel.name}": `} />
        </div>
      </div>
    </section>
  );
}
