import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";
import { Button } from "../components/form";
import { Icon } from "./Icon";
import { sheetStop, type SheetStop } from "./sheetStops";
import "./bottomSheet.css";

interface BottomSheetProps {
  label: string;
  onClose: () => void;
  onHeight?: (pixels: number) => void;
  full?: boolean;
  children: ReactNode;
}

const SHORT = 640;
const SHARE: Record<Exclude<SheetStop, "closed">, number> = { half: 0.5, full: 0.94 };

export function BottomSheet({ label, onClose, onHeight, full = false, children }: BottomSheetProps) {
  const sheet = useRef<HTMLElement>(null);
  const [stop, setStop] = useState<"half" | "full">("half");
  const [dragged, setDragged] = useState<number | null>(null);
  const start = useRef<{ y: number; height: number; moved: boolean } | null>(null);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  useEffect(() => {
    const host = sheet.current?.parentElement?.clientHeight ?? 0;
    onHeight?.(host * SHARE.half);
    return () => onHeight?.(0);
  }, [onHeight]);

  useEffect(() => {
    if (full && (sheet.current?.parentElement?.clientHeight ?? 0) < SHORT) setStop("full");
  }, [full]);

  const down = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || (event.target as Element).closest(".sheet__close")) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    start.current = { y: event.clientY, height: sheet.current?.offsetHeight ?? 0, moved: false };
  };
  const move = (event: PointerEvent<HTMLDivElement>) => {
    if (!start.current) return;
    const by = start.current.y - event.clientY;
    if (Math.abs(by) > 4) start.current.moved = true;
    if (start.current.moved) setDragged(Math.max(0, start.current.height + by));
  };
  const up = () => {
    const from = start.current;
    start.current = null;
    if (!from) return;
    if (!from.moved) {
      setStop((value) => (value === "half" ? "full" : "half"));
      return;
    }
    const host = sheet.current?.parentElement?.clientHeight ?? 1;
    const next = sheetStop((dragged ?? from.height) / host);
    setDragged(null);
    if (next === "closed") onClose();
    else setStop(next);
  };

  return (
    <section
      ref={sheet}
      className={`sheet${dragged === null ? "" : " sheet--dragging"}`}
      aria-label={label}
      style={{ height: dragged === null ? `${SHARE[stop] * 100}%` : dragged }}
    >
      <div
        className="sheet__handle"
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={() => { start.current = null; setDragged(null); }}
      >
        <span className="sheet__grip" aria-hidden="true" />
        <span className="visually-hidden">
          <Button variant="plain" onClick={() => setStop(stop === "half" ? "full" : "half")}>
            {stop === "half" ? `Make ${label} taller` : `Make ${label} shorter`}
          </Button>
        </span>
        <Button variant="plain" className="sheet__close" aria-label={`Close ${label}`} onClick={onClose}>
          <Icon name="close" size={18} />
        </Button>
      </div>
      <div className="sheet__body">{children}</div>
    </section>
  );
}
