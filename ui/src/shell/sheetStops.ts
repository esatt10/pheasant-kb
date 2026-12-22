export type SheetStop = "closed" | "half" | "full";

export function sheetStop(share: number): SheetStop {
  if (share < 0.28) return "closed";
  return share < 0.7 ? "half" : "full";
}
