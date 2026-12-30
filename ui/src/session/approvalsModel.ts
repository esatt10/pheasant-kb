export interface NamedItem { n: number; kind: string; label: string; state: string; note: string | null }

export interface Approval {
  id: string;
  state: string;
  title: string;
  list?: string;
  rows?: { label: string; value: string }[];
  warnings?: string[];
  then_says?: string[];
  items?: { address: string; title?: string; why?: string }[];
  danger?: boolean;
  confirm: string;
  session: string;
  created_at: string;
  expires_at: string;
  can_press: boolean;
  result: { says?: string; step?: string } | null;
}

export interface OneApproval extends Approval {
  named: NamedItem[];
  total: number;
  counts: Record<string, number>;
  next: number | null;
}

export interface Held { id: string; kind: string; label: string; kb_id: string | null; until: string }

const STATES: Record<string, string> = {
  waiting: "Waiting for you",
  running: "Under way. Press again to go on",
  done: "Done",
  declined: "Declined",
  lapsed: "Lapsed, nothing was changed",
};

export const approvalState = (state: string) => STATES[state] ?? state;

export const openToPress = (one: { state: string }) => one.state === "waiting" || one.state === "running";

export function itemSays(item: NamedItem): string {
  if (item.state === "held") return "Deleted, kept for now";
  if (item.state === "left_out") return item.note ?? "Left alone";
  return "";
}

export function pressSays(one: OneApproval): string {
  const left = one.counts.waiting ?? 0;
  return one.total && left && left < one.total ? `Delete the next part (${left.toLocaleString("en-US")} left)` : one.confirm;
}

export function leaves(until: string, now: number): string {
  const days = Math.ceil((Date.parse(until) - now) / 86_400_000);
  if (days <= 0) return "Leaves for good today";
  return days === 1 ? "Leaves for good in a day" : `Leaves for good in ${days} days`;
}
