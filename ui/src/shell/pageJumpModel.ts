export const LONG = 2;
export const MOST = 60;

export interface Size {
  scrollHeight: number;
  clientHeight: number;
}

export interface Box {
  left: number;
  right: number;
  bottom: number;
}

export function isLong(size: Size): boolean {
  return size.clientHeight > 0 && size.scrollHeight >= size.clientHeight * LONG;
}

export function place(scroller: Box, main: Box, wholePage: boolean): { x: number; y: number } {
  const beside = wholePage && scroller.right + 60 <= main.right;
  return { x: beside ? scroller.right + 8 : scroller.right - 60, y: scroller.bottom - 12 };
}

export function current(tops: number[], line: number): number {
  let found = -1;
  tops.forEach((top, at) => {
    if (top <= line) found = at;
  });
  return found;
}

export function named(text: string | null | undefined): string {
  const said = (text ?? "").replace(/\s+/g, " ").trim();
  return said.length > 70 ? `${said.slice(0, 69).trimEnd()}…` : said;
}
