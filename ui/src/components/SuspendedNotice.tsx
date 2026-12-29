import { Button } from "./form";
import { useEffect, useState } from "react";
import { api, onAccessSuspended, setApiToken } from "../api/client";
import { leave } from "../api/person";

export function SuspendedNotice() {
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => onAccessSuspended((text) => setMessage((shown) => shown ?? text)), []);
  if (!message) return null;
  return (
    <div className="suspended-notice" role="alertdialog" aria-modal="true" aria-labelledby="suspended-title">
      <div className="suspended-notice__card">
        <h1 id="suspended-title">Access is paused</h1>
        <p>{message}</p>
        <div className="suspended-notice__actions">
          <Button variant="primary" type="button" onClick={() => window.location.reload()}>
            Try again
          </Button>
          <Button
            type="button"
            onClick={() => {
              api
                .signOut()
                .catch(() => undefined)
                .finally(() => {
                  setApiToken("");
                  leave();
                });
            }}
          >
            Sign out
          </Button>
        </div>
      </div>
    </div>
  );
}
