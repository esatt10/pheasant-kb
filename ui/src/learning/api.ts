import { request } from "../api/client";

export interface PageRef {
  source: string;
  path: string;
}

export interface CorrectionField {
  key: string;
  label: string;
  value: unknown;
  type: string;
  options: string[];
  multiple: boolean;
  says: string;
}

export interface CorrectionSubject {
  extension: string;
  source: string;
  id: string;
  name: string;
  fields: CorrectionField[];
}

export interface CorrectionDraft {
  said: string;
  correct: string;
  wrong: string | null;
  question: string | null;
  answer_id: string | null;
  documents: PageRef[];
  subjects: CorrectionSubject[];
  suggested: { subject: number; field: string; value: string } | null;
  can_correct: boolean;
}

export type CorrectionState = "active" | "proposed" | "replaced" | "undone";

export interface Correction {
  id: string;
  state: CorrectionState;
  question: string | null;
  wrong: string | null;
  correct: string;
  note: string | null;
  documents: PageRef[];
  field: { extension: string; source: string; id: string; field: string; label: string } | null;
  person: string | null;
  created_at: string;
  since: string | null;
  until: string | null;
  ended_by: string | null;
  undo_note?: string | null;
  can_undo: boolean;
  can_decide: boolean;
}

export interface CorrectionList {
  as_of: string | null;
  total: number;
  counts: Record<CorrectionState, number>;
  corrections: Correction[];
  next_offset: number | null;
}

export interface Mark {
  id: string;
  answer_id: string;
  question: string;
  marked_at: string;
  marked_by: string | null;
  undone_at: string | null;
  undone_by: string | null;
  pages_left_out: string[];
}

export interface UseCounts {
  found: number;
  cited: number;
  opened: number;
  last_used_at?: string | null;
}

export interface UseRow extends UseCounts {
  name: string;
  documents?: number;
  documents_used?: number;
}

export interface UseDay extends UseCounts {
  day: string;
}

export interface UseReport {
  days: number;
  since: string;
  total: UseCounts & { documents?: number; documents_used?: number };
  trend: UseDay[];
  sources?: UseRow[];
  documents?: UseRow[];
  next_offset?: number | null;
  ever?: UseCounts & { first_used_on: string | null };
  log?: { at: string; kind: string; cited: boolean; rank: number | null; surface: string | null; question: string | null; person?: string | null }[];
  log_kept_days?: number;
}

const post = <T,>(url: string, body: object) => request<T>(url, { method: "POST", body: JSON.stringify(body) });

function query(values: Record<string, string | number | boolean | null | undefined>): string {
  const kept = Object.entries(values).filter(([, value]) => value !== null && value !== undefined && value !== "");
  return kept.length ? `?${new URLSearchParams(kept.map(([key, value]) => [key, String(value)]))}` : "";
}

export const learningApi = {
  draft: (body: { said?: string; question?: string; answer?: string; answer_id?: string | null; documents: PageRef[] }) =>
    post<CorrectionDraft>("/corrections/draft", body),
  correct: (body: { correct: string; question?: string | null; wrong?: string | null; documents: PageRef[]; target?: object; answer_id?: string | null }) =>
    post<{ correction: Correction }>("/corrections", body),
  undoCorrection: (id: string) => post<{ correction: Correction }>(`/corrections/${encodeURIComponent(id)}/undo`, {}),
  decide: (id: string, action: "accept" | "reject") =>
    post<{ correction: Correction }>(`/corrections/${encodeURIComponent(id)}/decision`, { action }),
  corrections: (asked: { state?: string; as_of?: string; offset?: number }) =>
    request<CorrectionList>(`/corrections${query({ ...asked, limit: 50 })}`),
  marks: () => request<{ marks: Mark[]; everyone: boolean }>("/feedback?limit=200"),
  undoMark: (asked: { feedback_id?: string; interaction_id?: string }) =>
    post<{ undone: number; pages_brought_back?: string[] }>("/feedback/undo", asked),
  usage: (asked: { source_name?: string; path?: string; days: number; sort?: string; offset?: number }) =>
    request<UseReport>(`/usage/sources${query({ ...asked, limit: 50 })}`),
};
