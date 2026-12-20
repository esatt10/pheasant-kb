import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "./form";

const TOAST_EVENT = "pheasant:toast";
const TOAST_SECONDS = 9;

export interface ToastMessage {
  message: string;
  to?: string;
  linkLabel?: string;
}

export function showToast(toast: ToastMessage): void {
  window.dispatchEvent(new CustomEvent<ToastMessage>(TOAST_EVENT, { detail: toast }));
}

export function artifactToast(artifactId: string, message = "Saved to Artifacts"): void {
  showToast({ message, to: `/artifacts?artifact=${encodeURIComponent(artifactId)}`, linkLabel: "Open in Artifacts" });
}

export function ToastHost() {
  const [toast, setToast] = useState<ToastMessage | null>(null);
  useEffect(() => {
    const show = (event: Event) => setToast((event as CustomEvent<ToastMessage>).detail);
    window.addEventListener(TOAST_EVENT, show);
    return () => window.removeEventListener(TOAST_EVENT, show);
  }, []);
  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), TOAST_SECONDS * 1000);
    return () => window.clearTimeout(timer);
  }, [toast]);
  if (!toast) return null;
  return (
    <div className="toast" role="status" aria-live="polite">
      <span className="toast__message">{toast.message}</span>
      {toast.to ? (
        <Link className="toast__link" to={toast.to} onClick={() => setToast(null)}>
          {toast.linkLabel ?? "Open"}
        </Link>
      ) : null}
      <Button variant="ghost" size="small" onClick={() => setToast(null)} aria-label="Dismiss">
        ✕
      </Button>
    </div>
  );
}
