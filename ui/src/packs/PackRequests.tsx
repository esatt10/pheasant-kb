import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { packs } from "../api/packs";
import { Button } from "../components/form";
import "./packs.css";

export function PackRequests() {
  const queryClient = useQueryClient();
  const held = useQuery({ queryKey: ["pack-requests"], queryFn: packs.requests, retry: false });
  const decide = useMutation({
    mutationFn: (choice: { source: string; audience: string; agree: boolean }) => packs.decide(choice.source, choice.audience, choice.agree),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["pack-requests"] }),
  });
  const waiting = (held.data?.to_decide ?? []).filter((entry) => entry.status === "waiting");
  if (!waiting.length) return null;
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
      </ul>
      {decide.isError ? <p className="error" role="alert">{(decide.error as Error).message}</p> : null}
    </section>
  );
}
