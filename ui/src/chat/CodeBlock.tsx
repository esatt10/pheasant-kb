import { Button } from "../components/form";
import { useEffect, useState } from "react";

export function CodeBlock({ language, code }: { language: string; code: string }) {
  const [html, setHtml] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    let live = true;
    setHtml(null);
    import("../browser/highlight").then(({ highlightLines, languageFor }) => {
      if (live) setHtml(highlightLines(code, languageFor(language)).join("\n"));
    });
    return () => {
      live = false;
    };
  }, [code, language]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div className="answer-code-block">
      <div className="answer-code-block__bar">
        <span>{language || "code"}</span>
        <Button variant="ghost" size="small" type="button" onClick={copy} title="Copy this block">
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      <pre className="answer-code" data-language={language || undefined}>
        {html === null ? <code>{code}</code> : <code dangerouslySetInnerHTML={{ __html: html }} />}
      </pre>
    </div>
  );
}
