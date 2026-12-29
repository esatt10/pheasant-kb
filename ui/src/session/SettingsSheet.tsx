import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Button } from "../components/form";

export function SettingsSheet({
  open,
  onOpen,
  compact,
  chip,
  children,
}: {
  open: boolean;
  onOpen: (open: boolean) => void;
  compact: boolean;
  chip: string | null;
  children: ReactNode;
}) {
  const anchor = useRef<HTMLSpanElement>(null);
  const sheet = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open || !compact) return;
    const back = document.activeElement as HTMLElement | null;
    sheet.current?.querySelector<HTMLElement>("button")?.focus();
    return () => back?.focus();
  }, [open, compact]);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !document.querySelector(".modal")) onOpen(false);
    };
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Element;
      if (anchor.current && !anchor.current.contains(target) && !target.closest(".modal-scrim, .answer-settings")) onOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [open, onOpen]);
  const body = (
    <div
      id="composer-options"
      ref={sheet}
      role="dialog"
      aria-modal={compact || undefined}
      aria-label="Answer settings"
      className={`answer-settings${open ? " answer-settings--open" : ""}`}
    >
      <div className="answer-settings__head">
        <strong>Session settings</strong>
        <Button variant="ghost" size="small" onClick={() => onOpen(false)} aria-label="Close answer settings">Done</Button>
      </div>
      {children}
    </div>
  );
  return (
    <>
      {chip === null ? null : (
        <span className="settings-anchor" ref={anchor}>
          <Button
            variant="plain"
            className="settings-chip"
            aria-expanded={open}
            aria-controls="composer-options"
            aria-haspopup="dialog"
            onClick={() => onOpen(!open)}
            title="Session settings: web, model, reasoning, length, scope and more"
          >
            <span className="settings-chip__label">{chip}</span>
            <span aria-hidden="true">{open ? "▴" : "▾"}</span>
          </Button>
          {compact ? null : body}
        </span>
      )}
      {compact && open
        ? createPortal(
            <>
              <Button variant="plain" className="answer-settings__scrim" aria-label="Close answer settings" onClick={() => onOpen(false)} />
              {body}
            </>,
            document.body,
          )
        : null}
    </>
  );
}
