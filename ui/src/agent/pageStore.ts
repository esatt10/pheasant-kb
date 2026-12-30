import { useEffect, useSyncExternalStore } from "react";
import { keyOf, once, type Item } from "./pageModel";

const SHOWN_MS = 6_000;

export interface PageState {
  popup: boolean;
  open: readonly Item[];
  picked: readonly Item[];
  selected: readonly Item[];
  left: ReadonlySet<string>;
  touched: readonly string[];
}

const NONE: ReadonlySet<string> = new Set();
let state: PageState = { popup: false, open: [], picked: [], selected: [], left: NONE, touched: [] };
const held = new Map<object, Item>();
const chosen = new Map<object, readonly Item[]>();
const watching = new Set<() => void>();
let fading = 0;

function set(change: Partial<PageState>): void {
  state = { ...state, ...change };
  watching.forEach((tell) => tell());
}

function subscribe(tell: () => void): () => void {
  watching.add(tell);
  return () => watching.delete(tell);
}

export function usePageState(): PageState {
  return useSyncExternalStore(subscribe, () => state);
}

export function usePopupOpen(): boolean {
  return useSyncExternalStore(subscribe, () => state.popup);
}

export const popupIsOpen = () => state.popup;

export const popup = {
  show: () => set({ popup: true }),
  hide: () => set({ popup: false, picked: [], left: NONE }),
  toggle: () => (state.popup ? popup.hide() : popup.show()),
  moved: () => set({ picked: [], left: NONE }),
  leaveOut: (key: string) => set({ left: new Set([...state.left, key]), picked: state.picked.filter((one) => keyOf(one) !== key) }),
  pick: (item: Item, on: boolean) => {
    const others = state.picked.filter((one) => keyOf(one) !== keyOf(item));
    const left = new Set(state.left);
    left.delete(keyOf(item));
    set({ picked: on ? [...others, item] : others, left });
  },
};

export function useOpenItem(kind: string, id: string | null | undefined, name?: string): void {
  useEffect(() => {
    if (!id) return;
    const me = {};
    held.set(me, { kind, id, name });
    const left = new Set(state.left);
    left.delete(keyOf({ kind, id }));
    set({ open: once([...held.values()]), left });
    return () => {
      held.delete(me);
      set({ open: once([...held.values()]) });
    };
  }, [kind, id, name]);
}

export function useSelectedItems(kind: string, items: readonly { id: string; name: string }[]): void {
  const said = JSON.stringify(items);
  useEffect(() => {
    if (!items.length) return;
    const me = {};
    chosen.set(me, items.map((one) => ({ kind, ...one })));
    set({ selected: once([...chosen.values()].flat()) });
    return () => {
      chosen.delete(me);
      set({ selected: once([...chosen.values()].flat()) });
    };
  }, [kind, said]);
}

export function markTouched(items: readonly { kind: string; id: string }[]): void {
  if (!items.length) return;
  window.clearTimeout(fading);
  set({ touched: [...new Set([...state.touched, ...items.map(keyOf)])] });
  fading = window.setTimeout(() => set({ touched: [] }), SHOWN_MS);
}
