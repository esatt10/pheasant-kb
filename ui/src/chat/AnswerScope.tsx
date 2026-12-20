import type { AnswerScope as Scope } from "../api/types";

export function AnswerScope({ scope }: { scope: Scope }) {
  const where = scope.path_prefix
    ? `${scope.kind === "file" ? "from" : "in"} ${scope.source_name}/${scope.path_prefix}`
    : scope.source_name
      ? `in ${scope.source_name}`
      : null;
  if (!where && !scope.excluded.length) return null;
  const keywords = scope.keywords.length ? ` (${scope.keywords.join(" ")})` : "";
  return (
    <p className="msg__hint answer-scope">
      {where ? <span className="pill pill--accent">only {where}{keywords}</span> : null}
      {scope.excluded.length ? (
        <span className="pill" title={scope.excluded.join("\n")}>
          left out {scope.excluded.length === 1 ? scope.excluded[0] : `${scope.excluded.length} documents`}
        </span>
      ) : null}
    </p>
  );
}
