import { useState } from "react";

export function CopyLine({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="code-line">
      <code>{command}</code>
      <button
        className="btn btn--small btn--ghost"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(command);
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1600);
          } catch {
          }
        }}
      >
        {copied ? "copied" : "copy"}
      </button>
    </div>
  );
}
