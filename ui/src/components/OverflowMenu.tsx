import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";

export interface OverflowItem {
  id: string;
  label: string;
  /** Hidden from a person without it, as the matching page button was. */
  permission?: string;
  danger?: boolean;
  /** A page to open instead of something to run. */
  to?: string;
  onSelect?: () => void;
  /**
   * Ask twice: the first choice turns the item into this label, the second
   * runs it, and the item disarms itself after four seconds. For removals.
   */
  confirm?: string;
  disabled?: boolean;
  /** A rule above the item, to group what follows. */
  separated?: boolean;
}

/**
 * The ⋯ button that holds a row's secondary actions.
 *
 * A source row used to carry up to eleven buttons side by side; on a phone
 * they wrapped into a wall above the next row. The row now shows one primary
 * action and this. It is a menu button: Enter, Space or ↓ opens it on the
 * first item, the arrows move, Home and End jump, Escape closes and returns
 * focus to the button, and choosing an item closes it (a confirm item stays
 * open to be chosen again).
 */
export function OverflowMenu({ label, items }: { label: string; items: readonly OverflowItem[] }) {
  const [open, setOpen] = useState(false);
  const [armed, setArmed] = useState<string | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const id = useId();

  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(null), 4000);
    return () => window.clearTimeout(timer);
  }, [armed]);

  useLayoutEffect(() => {
    const trigger = button.current;
    const popup = menu.current;
    if (!open || !trigger || !popup) return;

    const page = trigger.closest("main");
    const viewport = window.visualViewport;
    let frame = 0;
    let previous: number[] = [];
    const follow = () => {
      const anchor = trigger.getBoundingClientRect();
      const content = page?.getBoundingClientRect();
      const viewportX = viewport?.offsetLeft ?? 0;
      const viewportY = viewport?.offsetTop ?? 0;
      const left = viewportX + 8;
      const right = viewportX + (viewport?.width ?? document.documentElement.clientWidth) - 8;
      // The page ends at the bottom navigation on a phone. The portal keeps
      // the menu out of the table's scroll container, but inside that space.
      const top = Math.max(viewportY, content?.top ?? 0) + 8;
      const bottom = Math.min(viewportY + (viewport?.height ?? window.innerHeight), content?.bottom ?? Infinity) - 8;
      if (anchor.bottom <= top || anchor.top >= bottom) {
        setOpen(false);
        setArmed(null);
        return;
      }

      // Permissions, fonts, or a status banner can shift the row while the
      // menu is open, without the scroll container itself changing size.
      const geometry = [anchor.right, anchor.top, anchor.bottom, left, right, top, bottom, popup.offsetWidth, popup.scrollHeight];
      if (geometry.some((value, index) => value !== previous[index])) {
        previous = geometry;
        popup.style.minWidth = `${Math.min(200, right - left)}px`;
        popup.style.maxWidth = `${right - left}px`;
        const width = popup.getBoundingClientRect().width;
        const height = popup.scrollHeight + popup.offsetHeight - popup.clientHeight;
        const gap = 6;
        const below = bottom - anchor.bottom - gap;
        const above = anchor.top - gap - top;
        const openBelow = below >= height || below >= above;
        const maxHeight = openBelow ? below : above;
        popup.style.maxHeight = `${maxHeight}px`;
        popup.style.left = `${Math.min(Math.max(anchor.right - width, left), right - width)}px`;
        // Measure after clamping. Wrapped actions and fractional line heights
        // can make the rendered menu shorter than its integer scrollHeight.
        const renderedHeight = popup.getBoundingClientRect().height;
        popup.style.top = `${openBelow ? anchor.bottom + gap : anchor.top - gap - renderedHeight}px`;
      }
      frame = window.requestAnimationFrame(follow);
    };
    follow();
    return () => window.cancelAnimationFrame(frame);
  }, [open, armed]);

  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>("[role=menuitem]:not([aria-disabled=true])")?.focus({ preventScroll: true });
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target)) close(false);
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [open]);

  function close(refocus = true) {
    setOpen(false);
    setArmed(null);
    if (refocus) button.current?.focus({ preventScroll: true });
  }

  function onMenuKey(event: React.KeyboardEvent) {
    const entries = Array.from(menu.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? []);
    const at = entries.indexOf(document.activeElement as HTMLElement);
    const move = (to: number) => entries[(to + entries.length) % entries.length]?.focus();
    if (event.key === "ArrowDown") move(at + 1);
    else if (event.key === "ArrowUp") move(at - 1);
    else if (event.key === "Home") move(0);
    else if (event.key === "End") move(entries.length - 1);
    else if (event.key === "Escape") close();
    else if (event.key === "Tab") close();
    else return;
    if (event.key !== "Tab") event.preventDefault();
  }

  function choose(item: OverflowItem) {
    if (item.disabled) return;
    if (item.confirm && armed !== item.id) {
      setArmed(item.id);
      return;
    }
    close();
    item.onSelect?.();
  }

  return (
    <span className="overflow">
      <button
        ref={button}
        type="button"
        className="btn btn--small btn--icon overflow__button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => (open ? close() : setOpen(true))}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" && !open) {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span aria-hidden="true">⋯</span>
      </button>
      {open ? createPortal(
        <div ref={menu} id={id} className="menu overflow__menu" role="menu" aria-label={label} onKeyDown={onMenuKey}>
          {items.map((item) => {
            const text = armed === item.id && item.confirm ? item.confirm : item.label;
            const className = `menu__item${item.danger ? " menu__item--danger" : ""}${armed === item.id ? " menu__item--armed" : ""}${item.separated ? " menu__item--separated" : ""}`;
            return item.to ? (
              <Link key={item.id} to={item.to} role="menuitem" tabIndex={-1} className={className} data-permission={item.permission} onClick={() => close(false)}>
                {text}
              </Link>
            ) : (
              <button
                key={item.id}
                type="button"
                role="menuitem"
                tabIndex={-1}
                className={className}
                data-permission={item.permission}
                aria-disabled={item.disabled || undefined}
                onClick={() => choose(item)}
              >
                {text}
              </button>
            );
          })}
        </div>, document.body
      ) : null}
    </span>
  );
}
