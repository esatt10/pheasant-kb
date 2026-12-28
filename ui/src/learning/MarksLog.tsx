import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { learningApi, type Mark } from "./api";
import "./learning.css";

const when = (iso: string) => new Date(iso).toLocaleString();

export function MarksLog() {
  const marks = useQuery({ queryKey: ["marks"], queryFn: learningApi.marks });
  if (marks.isLoading) return <SkeletonRows label="Loading the log" />;
  if (marks.isError) return <p className="error" role="alert">{serviceErrorMessage(marks.error)}</p>;
  const rows = marks.data?.marks ?? [];
  return (
    <>
      <p className="muted">
        Answers {marks.data?.everyone ? "people" : "you"} marked unanswered. Undo one that was fine after all: its question leaves the gaps and its web pages come back.
      </p>
      {rows.length ? <ul className="learnlog">{rows.map((mark) => <MarkRow key={mark.id} mark={mark} />)}</ul> : <p>Nothing has been marked unanswered.</p>}
    </>
  );
}

function MarkRow({ mark }: { mark: Mark }) {
  const client = useQueryClient();
  const undo = useMutation({
    mutationFn: () => learningApi.undoMark({ feedback_id: mark.id }),
    onSuccess: () => client.invalidateQueries(),
  });
  const left = mark.pages_left_out.length;
  return (
    <li>
      <div className="learnlog__what">
        <strong>{mark.question}</strong>
        <span className="muted small">
          Marked {when(mark.marked_at)}{mark.marked_by ? ` by ${mark.marked_by}` : ""}
          {mark.undone_at ? `. Undone ${when(mark.undone_at)}${mark.undone_by ? ` by ${mark.undone_by}` : ""}` : ""}
        </span>
        {left ? <span className="small" title={mark.pages_left_out.join("\n")}>{left === 1 ? "One web page" : `${left} web pages`} not kept because of it</span> : null}
        {undo.isError ? <span className="error small">{serviceErrorMessage(undo.error)}</span> : null}
      </div>
      {mark.undone_at ? null : <Button size="small" pending={undo.isPending} onClick={() => undo.mutate()} aria-label={`Undo: ${mark.question}`}>Undo</Button>}
    </li>
  );
}
