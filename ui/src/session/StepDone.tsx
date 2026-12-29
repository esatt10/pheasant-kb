import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, serviceErrorMessage } from "../components/form";
import { sessionsApi } from "./records";
import { addedSays, type SessionStep } from "./recordsModel";
import "./session.css";

const EVERY = 3_000;

export function useStep(id: string) {
  return useQuery({
    queryKey: ["agent-step", id],
    queryFn: () => sessionsApi.step(id),
    retry: false,
    refetchInterval: (query) => (query.state.data?.settled === false ? EVERY : false),
  });
}

export function UndoStep({ id, onUndone }: { id: string; onUndone?: () => void }) {
  const client = useQueryClient();
  const undo = useMutation({
    mutationFn: () => sessionsApi.undo(id),
    onSuccess: () => {
      void client.invalidateQueries();
      onUndone?.();
    },
  });
  if (undo.isSuccess) return <p role="status">{undo.data.says}</p>;
  return (
    <>
      <Button size="small" pending={undo.isPending} onClick={() => undo.mutate()}>Undo</Button>
      {undo.isError ? <p className="error small" role="alert">{serviceErrorMessage(undo.error)}</p> : null}
    </>
  );
}

export function Added({ step }: { step: SessionStep }) {
  if (!step.added?.length) return null;
  return (
    <>
      <p role="status">{addedSays(step.added)}</p>
      <ul className="step-added">
        {step.added.map((item) => (
          <li key={item.address} data-state={item.state}>
            <span className="step-added__address">{item.address}</span>
            <span className="muted">{item.says}</span>
          </li>
        ))}
      </ul>
    </>
  );
}

export function StepDone({ says, title, step, canUndo }: { says?: string; title: string; step?: string; canUndo?: boolean }) {
  return (
    <section className="fixcard step-done" aria-label={title}>
      <p>{says ?? title}</p>
      {step ? <LiveStep id={step} canUndo={Boolean(canUndo)} /> : null}
    </section>
  );
}

function LiveStep({ id, canUndo }: { id: string; canUndo: boolean }) {
  const held = useStep(id);
  return (
    <>
      {held.data ? <Added step={held.data} /> : null}
      {(held.data ? held.data.can_undo : canUndo) ? <div className="fixcard__actions"><UndoStep id={id} /></div> : null}
    </>
  );
}
