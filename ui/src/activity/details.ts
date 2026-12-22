import type { ComponentType } from "react";
import type { ActivityItem } from "./model";

export type ActivityDetail = ComponentType<{ item: ActivityItem; onChanged: () => void }>;

const DETAILS = new Map<string, ActivityDetail>();

export function registerActivityDetail(kind: string, detail: ActivityDetail): void {
  DETAILS.set(kind, detail);
}

export function activityDetail(kind: string): ActivityDetail | undefined {
  return DETAILS.get(kind);
}
