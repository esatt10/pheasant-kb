/**
 * Turning a cited passage into the line range the Text view highlights.
 *
 * A citation that carries no server `focus` (a web page cited before its
 * chunks were indexed) has only its snippet, and the snippet's whitespace is
 * not the page's: the answer's passage is one line, while the indexed page
 * holds one item per line. So, like the rendered-view highlight, the match is
 * on letters and digits only, lowercased, and each kept character remembers
 * the line it came from.
 */

export interface PassageFocus {
  chunk_id: string;
  start_line: number | null;
  end_line: number | null;
  heading_path: null;
  excerpt: string;
}

const WORD = /[\p{L}\p{N}]/u;
/** A shorter passage is too common to place by a partial match. */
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

/** Where the passage starts in the compacted text, or -1. */
function locate(haystack: string, needle: string): number {
  const whole = haystack.indexOf(needle);
  if (whole >= 0 || needle.length < MIN_PROBE) return whole;
  const size = Math.min(PROBE, needle.length);
  // Probes from the start onward: a snippet usually opens on the page's own
  // words and drifts later, where the answer's wording took over.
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
