export interface PassageFocus {
  chunk_id: string;
  start_line: number | null;
  end_line: number | null;
  heading_path: null;
  excerpt: string;
}

const WORD = /[\p{L}\p{N}]/u;
const MIN_PROBE = 12;
const PROBE = 32;

function compact(text: string, track: boolean): { chars: string; lines: number[] } {
  let chars = "";
  const lines: number[] = [];
  let line = 0;
  for (const ch of text) {
    if (ch === "\n") {
      line += 1;
      continue;
    }
    if (!WORD.test(ch)) continue;
    const low = ch.toLowerCase();
    chars += low;
    if (track) for (let i = 0; i < low.length; i += 1) lines.push(line);
  }
  return { chars, lines };
}

function locate(haystack: string, needle: string): number {
  const whole = haystack.indexOf(needle);
  if (whole >= 0 || needle.length < MIN_PROBE) return whole;
  const size = Math.min(PROBE, needle.length);
  for (let offset = 0; offset + size <= needle.length; offset += size) {
    const at = haystack.indexOf(needle.slice(offset, offset + size));
    if (at >= 0) return Math.max(0, at - offset);
  }
  return -1;
}

export function focusFromPassage(text: string, passage: string | null | undefined): PassageFocus | null {
  const wanted = passage?.trim();
  if (!wanted) return null;
  const miss: PassageFocus = { chunk_id: "", start_line: null, end_line: null, heading_path: null, excerpt: wanted };
  const page = compact(text, true);
  const needle = compact(wanted, false).chars;
  if (!needle || !page.chars) return miss;
  const start = locate(page.chars, needle);
  if (start < 0) return miss;
  const end = Math.min(page.chars.length, start + needle.length) - 1;
  return {
    chunk_id: "",
    start_line: page.lines[start] + 1,
    end_line: page.lines[end] + 1,
    heading_path: null,
    excerpt: wanted,
  };
}
