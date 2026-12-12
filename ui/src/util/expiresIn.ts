/** "in 3 days", "in 5 hours", "today": when a short-lived one is archived. */
export function expiresIn(at: string | null, now = Date.now()): string | null {
  if (!at) return null;
  const ms = Date.parse(at) - now;
  if (Number.isNaN(ms)) return null;
  if (ms <= 0) return "now";
  const hours = Math.round(ms / 3_600_000);
  if (hours < 24) return hours <= 1 ? "within the hour" : `in ${hours} hours`;
  const days = Math.round(hours / 24);
  return days === 1 ? "tomorrow" : `in ${days} days`;
}
