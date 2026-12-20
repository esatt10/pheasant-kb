import { useSession } from "../state/session";
import { Button } from "../components/form";

export function OmitToggle({ source, path }: { source: string; path: string }) {
  const { state, dispatch } = useSession();
  const document = `${source}/${path}`;
  const omitted = state.excluded.includes(document);
  const scoped = state.pathScope?.kind === "file" && state.pathScope.source === source && state.pathScope.path === path;
  return (
    <Button variant="plain"
      className={`scope-toggle${omitted ? " scope-toggle--omitted" : ""}`}
      aria-pressed={omitted}
      disabled={scoped && !omitted}
      onClick={() => dispatch({ type: "toggle-excluded", document })}
      title={
        omitted
          ? `${document} is left out of every answer. Click to search it again.`
          : scoped
            ? "Questions are answered only from this file, so it cannot also be left out"
            : `Leave ${document} out of every answer`
      }
    >
      <span className="scope-toggle__icon" aria-hidden>
        ⊘
      </span>
      {omitted ? "Omitted from answers" : "Omit from answers"}
    </Button>
  );
}
