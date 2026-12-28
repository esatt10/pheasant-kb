import DOMPurify from "dompurify";
import { Marked } from "marked";
import { useMemo } from "react";
import { PageLinks } from "../findings/PageLinks";
import { mathExtension, renderMath } from "../util/math";
import { citedPages, type TaskCitation } from "./api";

const marked = new Marked({ gfm: true, breaks: true }, mathExtension);

export function AnswerText({ answer, citations }: { answer: string | null; citations: TaskCitation[] }) {
  const html = useMemo(
    () => renderMath(DOMPurify.sanitize(marked.parse(answer ?? "", { async: false }) as string, { FORBID_TAGS: ["style", "img"] })),
    [answer],
  );
  return (
    <>
      <div className="markdown" dangerouslySetInnerHTML={{ __html: html }} />
      <PageLinks pages={citedPages(citations)} />
    </>
  );
}
