import { Button } from "./form";
import { useState } from "react";

export function CopyLine({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="code-line">
      <code>{command}</code>
      <Button variant="ghost" size="small"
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
      </Button>
    </div>
  );
}
