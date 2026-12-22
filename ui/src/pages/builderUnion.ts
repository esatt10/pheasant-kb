interface Rule {
  include: boolean;
  selector: { type: string; kb?: string };
}

export function unionRequest(value: string | null): string[] {
  return [...new Set((value ?? "").split(",").map((id) => id.trim()).filter(Boolean))];
}

export function unionPlan(
  wanted: readonly string[],
  visible: readonly string[],
  rules: readonly Rule[],
): { add: string[]; unavailable: number } {
  const seen = wanted.filter((id) => visible.includes(id));
  const held = new Set(rules.filter((rule) => rule.include && rule.selector.type === "kb").map((rule) => rule.selector.kb));
  return { add: seen.filter((id) => !held.has(id)), unavailable: wanted.length - seen.length };
}
