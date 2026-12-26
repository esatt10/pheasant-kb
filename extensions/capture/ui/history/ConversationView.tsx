import { useEffect, useMemo, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Button, serviceErrorMessage } from "@pheasant/ui/components/form";
import { historyApi, type Edit } from "./api";
import { clock, dayKey, dayTitle, plural } from "./model";
import { Failure, ForgetBox, NameForm, PickForm, TurnLine, useRefresh } from "./parts";
import type { Turn } from "./types";

export function ConversationView({ id, turn }: { id: string; turn: string | null }) {
  const navigate = useNavigate();
  const refresh = useRefresh();
  const [doing, setDoing] = useState<"rename" | "move" | "topic" | "forget" | null>(null);
  const found = useInfiniteQuery({
    queryKey: ["ai-history", "conversation", id],
    queryFn: ({ pageParam }) => historyApi.conversation(id, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next,
    retry: false,
  });
  const channels = useQuery({ queryKey: ["ai-history", "channels", {}], queryFn: () => historyApi.channels(), enabled: doing === "move" });
  const topics = useQuery({ queryKey: ["ai-history", "topics", {}], queryFn: () => historyApi.topics(), enabled: doing === "topic" });
  const edit = useMutation({
    mutationFn: ({ kind, target, ...body }: Edit & { kind: "conversations" | "topics"; target: string }) => historyApi.edit(kind, target, body),
    onSuccess: async () => {
      setDoing(null);
      await refresh();
    },
  });
  const held = found.data?.pages[0];
  const turns = useMemo(() => found.data?.pages.flatMap((page) => page.turns) ?? [], [found.data]);
  const tools = useMemo(() => Object.assign({}, ...(found.data?.pages.map((page) => page.tools) ?? [])) as NonNullable<typeof held>["tools"], [found.data]);
  const here = turn !== null && turns.some((line) => line.id === turn);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = found;
  useEffect(() => {
    if (turn && !here && hasNextPage && !isFetchingNextPage) void fetchNextPage();
    if (here) document.getElementById(turn)?.scrollIntoView({ block: "center" });
  }, [turn, here, hasNextPage, isFetchingNextPage, fetchNextPage]);
  const back = () => navigate(-1);
  if (found.isLoading) return <p className="muted">Loading…</p>;
  if (found.isError || !held) {
    return (
      <div>
        <p className="error">{serviceErrorMessage(found.error, "This conversation could not be opened.")}</p>
        <Button onClick={() => navigate("/ai-history")}>Open the timeline</Button>
      </div>
    );
  }
  let day = "";
  return (
    <article aria-label={held.title}>
      <Button size="small" variant="ghost" onClick={back}>‹ Back</Button>
      <div className="aih-title">
        <h2>{held.title}</h2>
        <Button size="small" onClick={() => setDoing("rename")}>Rename</Button>
        <Button size="small" onClick={() => setDoing("move")}>Move</Button>
        <Button size="small" onClick={() => setDoing("topic")}>Set topic</Button>
        <Button size="small" variant="danger" onClick={() => setDoing("forget")}>Forget…</Button>
      </div>
      <p className="small muted">
        {held.product_name}
        {held.channel.name ? ` · ${held.channel.name}` : ""} · {plural(held.exchanges, "exchange")} · arrived by {held.routes.join(" and ")}
        {held.guessed ? " · where it begins and ends is a guess" : ""}
        {held.also_known_as.length > 0 ? ` · also known as ${held.also_known_as.join(", ")}` : ""}
      </p>
      {doing === "rename" ? (
        <NameForm label="New title" name={held.title} action="Save title" pending={edit.isPending} onCancel={() => setDoing(null)}
          onSave={(name) => edit.mutate({ kind: "conversations", target: held.id, action: "rename", revision: held.revision, name })} />
      ) : null}
      {doing === "move" ? (
        <PickForm label="Move to which channel?" options={(channels.data?.items ?? []).filter((item) => item.id !== held.channel.id)} action="Move"
          pending={edit.isPending} onCancel={() => setDoing(null)}
          onPick={(channel) => edit.mutate({ kind: "conversations", target: held.id, action: "move", revision: held.revision, channel })} />
      ) : null}
      {doing === "topic" ? (
        <PickForm label="What is this conversation about?" options={topics.data?.items ?? []} action="Set topic" pending={edit.isPending}
          onCancel={() => setDoing(null)}
          onPick={(id_) => {
            const topic = topics.data?.items.find((item) => item.id === id_);
            if (topic) edit.mutate({ kind: "topics", target: id_, action: "move", revision: topic.revision, conversation: held.id });
          }} />
      ) : null}
      {doing === "forget" ? (
        <ForgetBox filters={{ conversation: held.id }} what="this conversation" onCancel={() => setDoing(null)} onDone={() => navigate("/ai-history")} />
      ) : null}
      <Failure error={edit.error} fallback="That change was not saved." />
      <ol className="aih-turns">
        {turns.map((line, index) => {
          const key = dayKey(line.at);
          const fresh = key !== day;
          day = key;
          const last = turns[index + 1]?.exchange !== line.exchange;
          return (
            <li key={line.id} id={line.id} className={`aih-turn${line.id === turn ? " aih-turn--here" : ""}`}>
              {fresh ? <h3 className="aih-day">{dayTitle(key)}</h3> : null}
              <TurnLine turn={line} />
              <p className="small muted">{clock(line.at)}{line.masked.length > 0 ? ` · masked: ${line.masked.join(", ")}` : ""}</p>
              {line.voice === "assistant" ? <Marks line={line} /> : null}
              {last && (tools[String(line.exchange)]?.length ?? 0) > 0 ? (
                <details className="aih-tools">
                  <summary>{plural(tools[String(line.exchange)]?.length ?? 0, "tool call")}</summary>
                  <ul>
                    {tools[String(line.exchange)]?.map((call, at) => (
                      <li key={at}>
                        <b>{call.name}</b> {call.target ? <code>{call.target}</code> : null}{" "}
                        <span className="small muted">{call.worked === null ? "" : call.worked ? "worked" : "failed"} · output not kept</span>
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </li>
          );
        })}
      </ol>
      {hasNextPage ? <Button pending={isFetchingNextPage} onClick={() => void fetchNextPage()}>Show more</Button> : null}
    </article>
  );
}

function Marks({ line }: { line: Turn }) {
  const refresh = useRefresh();
  const mark = useMutation({ mutationFn: (given: "confirm" | "wrong" | "clear") => historyApi.mark(line.id, given), onSuccess: refresh });
  return (
    <div className="aih-actions">
      {line.mark ? (
        <Button size="small" pending={mark.isPending} onClick={() => mark.mutate("clear")}>Take that back</Button>
      ) : (
        <>
          <Button size="small" pending={mark.isPending} title="Keeps this line as your own decision" onClick={() => mark.mutate("confirm")}>Confirm</Button>
          <Button size="small" pending={mark.isPending} onClick={() => mark.mutate("wrong")}>Mark wrong</Button>
        </>
      )}
      <Failure error={mark.error} fallback="That was not saved." />
    </div>
  );
}
