import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, serviceErrorMessage } from "@pheasant/ui/components/form";
import { historyApi, type Edit } from "./api";
import { age, plural } from "./model";
import { Failure, NameForm, PickForm, useRefresh } from "./parts";
import type { Topic } from "./types";

export function Topics() {
  const found = useQuery({ queryKey: ["ai-history", "topics", {}], queryFn: () => historyApi.topics() });
  const items = found.data?.items ?? [];
  if (found.isLoading) return <p className="muted">Loading…</p>;
  if (found.isError) return <p className="error">{serviceErrorMessage(found.error, "Topics could not be loaded.")}</p>;
  return (
    <section aria-label="Topics">
      <p className="muted">
        {items.length === 0
          ? "No topics yet. New ones are suggested once a day, from what your conversations are about."
          : "A topic can run through many channels. Once you keep or name one, pheasant leaves it alone."}
      </p>
      <ul className="aih-rows">
        {items.map((topic) => (
          <TopicRow key={topic.id} topic={topic} others={items.filter((item) => item.id !== topic.id)} />
        ))}
      </ul>
    </section>
  );
}

export function TopicRow({ topic, others }: { topic: Topic; others: Topic[] }) {
  const refresh = useRefresh();
  const [doing, setDoing] = useState<"rename" | "join" | null>(null);
  const edit = useMutation({
    mutationFn: (body: Omit<Edit, "revision">) => historyApi.edit("topics", topic.id, { ...body, revision: topic.revision }),
    onSuccess: async () => {
      setDoing(null);
      await refresh();
    },
  });
  return (
    <li className="aih-row aih-row--stack">
      <div>
        <Link to={`/ai-history?topic=${encodeURIComponent(topic.id)}`}>{topic.name}</Link>
        <p className="small muted">
          {topic.suggested ? `Suggested, from ${plural(topic.conversations, "conversation")}` : plural(topic.conversations, "conversation")}
          {" · "}last touched {age(topic.newest_at, Date.now())}
          {topic.also_known_as.length > 0 ? ` · also known as ${topic.also_known_as.join(", ")}` : ""}
        </p>
      </div>
      <div className="aih-actions">
        {topic.suggested ? (
          <Button size="small" variant="primary" pending={edit.isPending} onClick={() => edit.mutate({ action: "confirm" })}>Keep</Button>
        ) : null}
        <Button size="small" aria-label={`Rename ${topic.name}`} onClick={() => setDoing("rename")}>Rename</Button>
        <Button size="small" aria-label={`${topic.name} is the same as another topic`} disabled={others.length === 0} onClick={() => setDoing("join")}>Same as…</Button>
      </div>
      {doing === "rename" ? (
        <NameForm label="New name" name={topic.name} action="Save name" pending={edit.isPending} onCancel={() => setDoing(null)}
          onSave={(name) => edit.mutate({ action: "rename", name })} />
      ) : null}
      {doing === "join" ? (
        <PickForm label="Same as which topic?" options={others} action="Join" pending={edit.isPending} onCancel={() => setDoing(null)}
          onPick={(into) => edit.mutate({ action: "join", into })} />
      ) : null}
      <Failure error={edit.error} fallback="That change was not saved." />
    </li>
  );
}
