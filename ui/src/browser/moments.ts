import type { MediaPlace, MediaUnit, SponsorSegment, VideoOffer } from "../api/media";

export function clock(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const [hours, minutes, seconds] = [Math.floor(total / 3600), Math.floor(total / 60) % 60, total % 60];
  const tail = `${minutes}:${String(seconds).padStart(2, "0")}`;
  return hours ? `${hours}:${tail.padStart(5, "0")}` : tail;
}

export function readClock(text: string): number | null {
  const match = /^(?:(?:(\d+):)?(\d{1,2}):)?(\d{1,5})$/.exec(text.trim());
  if (!match) return null;
  const [hours, minutes, seconds] = match.slice(1).map((part) => Number(part ?? 0));
  return (hours * 3600 + minutes * 60 + seconds) * 1000;
}

export function placeLabel(place: MediaPlace | null | undefined): string | null {
  if (!place) return null;
  if (place.start_ms !== undefined) return clock(place.start_ms);
  if (place.page !== undefined) return place.kind === "slide" ? `slide ${place.page}` : `p. ${place.page}`;
  return null;
}

export function timed(units: readonly MediaUnit[]): MediaUnit[] {
  return units
    .filter((unit) => unit.start_ms !== undefined && !unit.about)
    .sort((a, b) => (a.start_ms ?? 0) - (b.start_ms ?? 0));
}

export function momentAt(units: readonly MediaUnit[], ms: number): number {
  let found = -1;
  units.forEach((unit, index) => {
    if ((unit.start_ms ?? 0) <= ms) found = index;
  });
  return found;
}

const LEFT_OUT = new Set(["sure"]);

export function leftOut(mark: string | undefined): boolean {
  return mark !== undefined && LEFT_OUT.has(mark);
}

export function skipTo(segments: readonly SponsorSegment[], ms: number): number | null {
  const inside = segments.find((one) => leftOut(one.mark) && ms >= one.start_ms && ms < one.end_ms - 250);
  return inside ? inside.end_ms : null;
}

export function sponsorSays(segment: SponsorSegment): string {
  if (segment.mark === "cleared") return "Put back by a person, used in answers";
  const who = segment.sponsor ? `Sponsor: ${segment.sponsor}` : "Sponsor message";
  const by = segment.by === "person" ? "marked by a person" : segment.certainty ? `${Math.round(segment.certainty * 100)}% sure` : "";
  return [who, by].filter(Boolean).join(", ");
}

export function progressSays(state: string, reason: string | null): string {
  const said: Record<string, string> = {
    measuring: "Being measured, so its cost can be shown.",
    measured: "Waiting to be read.",
    waiting: "Waiting to be read.",
    needs_approval: "Waiting for an Admin to approve the cost.",
    reading: "Being read now.",
    ready: "Read. It appears in search after the next sync.",
    unreadable: "Can't be read.",
  };
  return [said[state] ?? state, reason].filter(Boolean).join(" ");
}

export function offerSays(offer: Pick<VideoOffer, "says" | "duration_ms" | "estimate">): string {
  const free = offer.estimate?.exact && !offer.estimate.dollars;
  const cost = offer.estimate && !free
    ? `Reading it costs ${offer.estimate.dollars < 0.01 ? "under $0.01" : `about $${offer.estimate.dollars.toFixed(2)}`}${offer.estimate.exact ? "" : ", guessed from its size"}.`
    : "";
  return [offer.says, offer.duration_ms ? `${clock(offer.duration_ms)} long.` : "", cost].filter(Boolean).join(" ");
}

export function videoFile(document: string): { source: string; path: string } | null {
  const found = /^file:([^:]+):(.+):branch=[^:]*$/.exec(document);
  return found ? { source: found[1], path: found[2] } : null;
}

export function addressesIn(text: string): string[] {
  const lines = text.split(/\r?\n/).flatMap((line) => {
    const words = line.trim().split(/\s+/);
    return words.every((word) => /^https?:\/\//i.test(word)) ? words : [line.trim()];
  });
  return [...new Set(lines.filter(Boolean))];
}

export function isPattern(address: string): boolean {
  return !/^https?:\/\//i.test(address) && /[*?]/.test(address);
}
