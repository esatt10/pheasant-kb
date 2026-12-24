import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { packs } from "../api/packs";
import { serving } from "../api/serving";
import { Button } from "../components/form";
import "./packs.css";

export function PackRequests() {
  const queryClient = useQueryClient();
  const held = useQuery({ queryKey: ["pack-requests"], queryFn: packs.requests, retry: false });
  const decide = useMutation({
    mutationFn: (choice: { source: string; audience: string; agree: boolean }) => packs.decide(choice.source, choice.audience, choice.agree),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["pack-requests"] }),
  });
  const parts = useQuery({ queryKey: ["serve-requests"], queryFn: serving.requests, retry: false });
  const agree = useMutation({
    mutationFn: (choice: { grant: string; source: string; agree: boolean }) => serving.decide(choice.grant, choice.source, choice.agree),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["serve-requests"] }),
  });
  const served = (parts.data?.to_decide ?? []).filter((entry) => entry.status === "waiting");
  const waiting = (held.data?.to_decide ?? []).filter((entry) => entry.status === "waiting");
  if (!waiting.length && !served.length) return null;
  return (
    <section className="section packs" aria-labelledby="pack-requests">
      <h2 className="section__title" id="pack-requests">Waiting for your yes</h2>
      <ul className="packs__list">
        {waiting.map((entry) => (
          <li key={`${entry.source}-${entry.audience}`}>
            <span>
              {entry.requested_by || "Someone"} wants to share <strong>{entry.source}</strong> with{" "}
              {entry.audience.startsWith("anyone") ? "anyone who gets the file" : <code className="packs__print">{entry.audience}</code>}
            </span>
            <span className="packs__choice">
              <Button size="small" variant="primary" disabled={decide.isPending} onClick={() => decide.mutate({ ...entry, agree: true })}>Agree</Button>
              <Button size="small" disabled={decide.isPending} onClick={() => decide.mutate({ ...entry, agree: false })}>Decline</Button>
            </span>
          </li>
        ))}
        {served.map((entry) => (
          <li key={`${entry.source}-${entry.grant}`}>
            <span>
              {entry.requested_by || "Someone"} wants <strong>{entry.company}</strong> to ask questions of <strong>{entry.source}</strong> ({entry.mode === "answers" ? "answers only" : "short passages"}
              {entry.ends_at ? `, until ${new Date(entry.ends_at).toLocaleDateString()}` : ""})
            </span>
            <span className="packs__choice">
              <Button size="small" variant="primary" disabled={agree.isPending} onClick={() => agree.mutate({ ...entry, agree: true })}>Agree</Button>
              <Button size="small" disabled={agree.isPending} onClick={() => agree.mutate({ ...entry, agree: false })}>Decline</Button>
            </span>
          </li>
        ))}
      </ul>
      {agree.isError ? <p className="error" role="alert">{(agree.error as Error).message}</p> : null}
      {decide.isError ? <p className="error" role="alert">{(decide.error as Error).message}</p> : null}
    </section>
  );
}
