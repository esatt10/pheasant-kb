import { useSession } from "../state/session";
import { selectedSources } from "../state/sourceScope";
import { Button } from "../components/form";

export function ScopeToggle({
  source,
  path,
  kind,
}: {
  source: string;
  path: string;
  kind: "folder" | "file";
}) {
  const { state, dispatch } = useSession();
  const scope = state.pathScope;
  const wholeSource = kind === "folder" && !path;
  const others = selectedSources(state).filter((name) => name !== source).length;
  const active = wholeSource
    ? state.sourceFilter === source && !others && !scope
    : scope?.source === source && scope.path === path;
  const where = wholeSource ? source : `${source}/${path}`;
  const label = active
    ? "Searching only here"
    : wholeSource
      ? others
        ? "Search only this source"
        : "Search this source"
      : kind === "file"
        ? "Search this file"
        : "Search this folder";

  const toggle = () => {
    if (wholeSource) {
      dispatch({ type: "set-path-scope", scope: null });
      dispatch({ type: "filter-source", source: active ? null : source });
    } else {
      dispatch({ type: "set-path-scope", scope: active ? null : { source, path, kind } });
    }
  };

  return (
    <Button variant="plain"
      className={`scope-toggle${active ? " scope-toggle--active" : ""}`}
      aria-pressed={active}
      onClick={toggle}
      title={
        active
          ? `Questions are answered only from ${where}. Click to search ${
              wholeSource ? "every source" : `all of ${source}`
            } again.`
          : `Answer questions only from ${where}${
              others ? `, instead of the ${others === 1 ? "other source" : `${others} other sources`} ticked` : ""
            }`
      }
    >
      <span className="scope-toggle__icon" aria-hidden>
        ⌖
      </span>
      {label}
    </Button>
  );
}
