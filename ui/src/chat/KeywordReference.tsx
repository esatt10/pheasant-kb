import { Button, TextInput } from "../components/form";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, RefObject } from "react";
import { createPortal } from "react-dom";
import type { AnswerKeyword } from "../api/types";

export const PHEASANT_PHRASES: { phrase: string; does: string }[] = [
  { phrase: "@pheasant list sources", does: "every source, with counts and status" },
  { phrase: "@pheasant source <name>", does: "one source: folders, types, links in and out" },
  { phrase: "@pheasant taxonomy <source>", does: "browse its folders and files (opens beside the chat)" },
  { phrase: "@pheasant list documents", does: "every document, a page at a time" },
  { phrase: "@pheasant pdfs in <source>", does: "filtered by type and source" },
  { phrase: "@pheasant documents matching <text>", does: "filtered by path" },
  { phrase: "@pheasant document <path>", does: "outline, symbols, links in and out" },
  { phrase: "@pheasant what links to <path>", does: "a document's backlinks" },
  { phrase: "@pheasant links to <path>", does: "the same, paged" },
  { phrase: "@pheasant links between <source> and <source>", does: "how two sources relate" },
  { phrase: "@pheasant cross-source links", does: "every link that crosses sources" },
  { phrase: "@pheasant how many documents", does: "counts" },
  { phrase: "@pheasant recent documents", does: "newest first" },
  { phrase: "@pheasant sync status", does: "health and the index queue" },
  { phrase: "@pheasant list documents page 2", does: "any listing, any page" },
  { phrase: "@pheasant more", does: "the next page of the last listing" },
  { phrase: "@pheasant how many documents @dir", does: "any listing, only the open folder" },
  { phrase: "@pheasant list documents @exclude <path>", does: "any listing, less a named document" },
];

const STORE_KEY = "pheasant.keywordReference";
const WIDTH = 360;
const MIN_WIDTH = 240;
const GAP = 12;

interface Placement {
  left: number;
  top: number;
}

interface Stored {
  open?: boolean;
  placement?: Placement | null;
}

function readStored(): Stored {
  try {
    return JSON.parse(window.localStorage.getItem(STORE_KEY) ?? "{}") as Stored;
  } catch {
    return {};
  }
}

function writeStored(value: Stored) {
  try {
    window.localStorage.setItem(STORE_KEY, JSON.stringify(value));
  } catch {
  }
}

export function useKeywordReference() {
  const [open, setOpen] = useState<boolean>(() => readStored().open === true);
  const set = useCallback((next: boolean) => {
    setOpen(next);
    writeStored({ ...readStored(), open: next });
  }, []);
  return { open, setOpen: set, toggle: () => set(!open) };
}

export function KeywordReference({
  keywords,
  draft,
  pinned,
  anchorRef,
  onClose,
  onInsert,
}: {
  keywords: AnswerKeyword[];
  draft: string;
  pinned: boolean;
  anchorRef: RefObject<HTMLElement>;
  onClose: () => void;
  onInsert: (text: string) => void;
}) {
  const [placement, setPlacement] = useState<Placement | null>(
    () => readStored().placement ?? null,
  );
  const [docked, setDocked] = useState<Placement & { height: number; width: number }>({
    left: 0,
    top: 0,
    height: 480,
    width: WIDTH,
  });
  const [filter, setFilter] = useState("");
  const cardRef = useRef<HTMLDivElement>(null);

  const typing = /^\s*@([\w-]*)$/.exec(draft);
  const prefix = (typing?.[1] ?? "").toLowerCase();
  const query = typing ? prefix : filter.trim().toLowerCase().replace(/^@/, "");
  const visible = pinned || Boolean(typing);

  useLayoutEffect(() => {
    if (!visible) return;
    const place = () => {
      const chat = anchorRef.current?.getBoundingClientRect();
      const viewport = { width: window.innerWidth, height: window.innerHeight };
      const top = Math.max(GAP, (chat?.top ?? 80) + GAP);
      const height = Math.max(240, (chat?.bottom ?? viewport.height) - top - GAP);
      const room = chat ? viewport.width - chat.right - 2 * GAP : 0;
      const width = room >= MIN_WIDTH ? Math.min(WIDTH, room) : Math.min(WIDTH, viewport.width - 2 * GAP);
      const left = room >= MIN_WIDTH ? (chat?.right ?? 0) + GAP : viewport.width - width - GAP;
      setDocked({ left, top, width, height: Math.min(height, viewport.height - top - GAP) });
    };
    place();
    window.addEventListener("resize", place);
    const observer =
      typeof ResizeObserver === "undefined" || !anchorRef.current
        ? null
        : new ResizeObserver(place);
    if (observer && anchorRef.current) observer.observe(anchorRef.current);
    return () => {
      window.removeEventListener("resize", place);
      observer?.disconnect();
    };
  }, [visible, anchorRef]);

  useEffect(() => {
    if (!visible) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && cardRef.current?.contains(document.activeElement)) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [visible, onClose]);

  if (!visible || keywords.length === 0) return null;

  const startDrag = (event: ReactPointerEvent<HTMLElement>) => {
    if ((event.target as HTMLElement).closest("button, input")) return;
    const card = cardRef.current?.getBoundingClientRect();
    if (!card) return;
    event.preventDefault();
    const dx = event.clientX - card.left;
    const dy = event.clientY - card.top;
    let last: Placement = { left: card.left, top: card.top };
    const move = (moved: PointerEvent) => {
      last = {
        left: clamp(moved.clientX - dx, 0, window.innerWidth - card.width),
        top: clamp(moved.clientY - dy, 0, window.innerHeight - 48),
      };
      setPlacement(last);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      writeStored({ ...readStored(), placement: last });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const dock = () => {
    setPlacement(null);
    writeStored({ ...readStored(), placement: null });
  };

  const matches = (keyword: AnswerKeyword) =>
    !query ||
    [keyword.keyword, ...keyword.aliases].some((name) => name.slice(1).startsWith(query)) ||
    (!typing && keyword.summary.toLowerCase().includes(query));
  const shown = keywords.filter(matches);
  const groups = new Map<string, AnswerKeyword[]>();
  for (const keyword of shown) {
    groups.set(keyword.group, [...(groups.get(keyword.group) ?? []), keyword]);
  }
  const phrases = PHEASANT_PHRASES.filter(
    (row) =>
      !query ||
      (typing ? "pheasant".startsWith(query) : row.phrase.toLowerCase().includes(query)),
  );
  const at = placement ?? docked;

  return createPortal(
    <div
      ref={cardRef}
      className="keyref"
      role="dialog"
      aria-modal="false"
      aria-label="Keyword quick reference"
      style={{
        left: at.left,
        top: at.top,
        width: placement ? Math.min(WIDTH, window.innerWidth - 2 * GAP) : docked.width,
        maxHeight: placement ? window.innerHeight - placement.top - GAP : docked.height,
      }}
    >
      <header className="keyref__head" onPointerDown={startDrag} title="Drag to move">
        <span className="keyref__title">@ keywords</span>
        {placement ? (
          <Button size="small" type="button" onClick={dock}>
            Dock
          </Button>
        ) : null}
        <Button variant="icon" size="small"
          type="button"
          onClick={onClose}
          aria-label="Close the keyword reference"
          title="Close (Esc)"
        >
          ×
        </Button>
      </header>
      <p className="keyref__rule">
        Start a message with a keyword; several can lead (<code>@detailed @table …</code>).
        <code>@pheasant</code> and the scope keywords (<code>@current</code>, <code>@dir</code>,{" "}
        <code>@exclude name</code>) work anywhere; the scope ones read what the taxonomy view has open.
        {typing ? " Tab completes the first match." : ""}
      </p>
      {typing ? null : (
        <TextInput plain
          className="keyref__filter"
          type="search"
          placeholder="Filter…"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          aria-label="Filter keywords"
        />
      )}
      <div className="keyref__body">
        {[...groups.entries()].map(([group, members]) => (
          <section key={group} className="keyref__group">
            <h4>{group}</h4>
            {members.map((keyword) => (
              <div key={keyword.keyword} className="keyref__row">
                <Button variant="plain"
                  type="button"
                  className="keyref__keyword"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => onInsert(keyword.keyword)}
                  title={`Start the message with ${keyword.keyword}`}
                >
                  {keyword.keyword}
                </Button>
                <div className="keyref__about">
                  <span>{keyword.summary.replace(/`/g, "")}</span>
                  {keyword.aliases.length ? (
                    <span className="keyref__aliases">
                      Same as typing {joinOr(keyword.aliases)}
                    </span>
                  ) : null}
                  <Button variant="plain"
                    type="button"
                    className="keyref__example"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => onInsert(`=${keyword.example}`)}
                    title="Use this example"
                  >
                    {keyword.example}
                  </Button>
                </div>
              </div>
            ))}
          </section>
        ))}
        {phrases.length && keywords.some((k) => k.keyword === "@pheasant") ? (
          <section className="keyref__group">
            <h4>@pheasant asks the index</h4>
            {phrases.map((row) => (
              <Button variant="plain"
                type="button"
                key={row.phrase}
                className="keyref__phrase"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => onInsert(`=${row.phrase}`)}
                title="Use this"
              >
                <code>{row.phrase}</code>
                <span>{row.does}</span>
              </Button>
            ))}
          </section>
        ) : null}
        {shown.length === 0 && phrases.length === 0 ? (
          <p className="keyref__none">No keyword starts with “@{query}”.</p>
        ) : null}
      </div>
    </div>,
    document.body,
  );
}

export function keywordMatches(draft: string, keywords: AnswerKeyword[]): AnswerKeyword[] {
  const typing = /^\s*@([\w-]*)$/.exec(draft);
  if (!typing) return [];
  const prefix = typing[1].toLowerCase();
  return keywords.filter((keyword) =>
    [keyword.keyword, ...keyword.aliases].some((name) => name.slice(1).startsWith(prefix)),
  );
}

export function insertKeyword(draft: string, inserted: string): string {
  if (inserted.startsWith("=")) {
    const example = inserted.slice(1);
    const slot = example.indexOf("<");
    return slot >= 0 ? example.slice(0, slot) : `${example} `;
  }
  if (/^\s*@[\w-]*$/.test(draft)) return `${inserted} `;
  return `${inserted} ${draft.trimStart()}`;
}

function joinOr(names: string[]): string {
  return names.length < 2
    ? names.join("")
    : `${names.slice(0, -1).join(", ")} or ${names[names.length - 1]}`;
}

function clamp(value: number, low: number, high: number): number {
  return Math.min(Math.max(value, low), Math.max(low, high));
}
