import { useRef, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { Button } from "../components/form";

export type RailItem = { label: string; icon: string; onClick?: () => void; to?: string; pressed?: boolean; disabled?: boolean };

const ICONS: Record<string, string> = {
  folders: "M3 6a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10H3z",
  topics: "M12 7v5M6 17v-5h12v5M12 2.5a2.5 2.5 0 1 1 0 5a2.5 2.5 0 1 1 0-5M6 16.5a2.5 2.5 0 1 1 0 5a2.5 2.5 0 1 1 0-5M18 16.5a2.5 2.5 0 1 1 0 5a2.5 2.5 0 1 1 0-5",
  concept: "M10 3a7 7 0 1 1 0 14a7 7 0 1 1 0-14M15 15l6 6M7 10h6M10 7v6",
  draw: "M4 4h6M14 4h6M4 4v6M20 4v6M4 14v6M20 14v6M4 20h6M14 20h6",
  arrange: "M3 4h6v4H3zM15 2h6v4h-6zM15 10h6v4h-6zM15 18h6v4h-6zM9 6h3v14h3M12 12h3M12 4h3",
  collapse: "M4 6h16M4 12h10M4 18h6M17 15l3 3-3 3",
  add: "M12 5v14M5 12h14",
  restore: "M4 12a8 8 0 1 0 3-6.2M4 4v4h4",
  catalog: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  boards: "M4 4h16v16H4zM4 9h16M9 9v11",
  back: "M15 5l-7 7 7 7",
};

export function BuilderRail({ items }: { items: RailItem[] }) {
  const rail = useRef<HTMLElement>(null);
  const move = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp" && event.key !== "Home" && event.key !== "End") return;
    const controls = Array.from(rail.current?.querySelectorAll<HTMLElement>("button:not(:disabled), a") ?? []);
    const index = controls.indexOf(document.activeElement as HTMLElement);
    if (!controls.length) return;
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? controls.length - 1 :
      (index + (event.key === "ArrowDown" ? 1 : -1) + controls.length) % controls.length;
    controls[next].focus();
  };
  return <nav className="builder-rail" ref={rail} aria-label="Builder tools" onKeyDown={move}>
    {items.map(item => {
      const glyph = <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={ICONS[item.icon] ?? ICONS.add} /></svg>;
      const tip = <span className="builder-rail__label" role="tooltip">{item.label}</span>;
      return item.to
        ? <Link key={item.label} className="builder-rail__item" to={item.to} aria-label={item.label} data-label={item.label}>{glyph}{tip}</Link>
        : <Button key={item.label} variant="plain" className="builder-rail__item" aria-label={item.label} data-label={item.label}
          aria-pressed={item.pressed === undefined ? undefined : item.pressed} disabled={item.disabled} onClick={item.onClick}>{glyph}{tip}</Button>;
    })}
  </nav>;
}
