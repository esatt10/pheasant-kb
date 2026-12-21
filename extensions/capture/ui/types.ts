export type CaptureOrigin = "capture" | "added" | "trail" | "agent";

export interface CaptureSummary {
  capture_id: string;
  knowledge_base: string;
  source: string;
  path: string;
  origin: CaptureOrigin;
  url: string;
  title: string;
  note: string;
  highlights: number;
  version: number;
  captured_at: string;
  updated_at: string;
  private: boolean;
}

export interface CaptureHighlight {
  seq: number;
  exact: string;
  prefix: string;
  suffix: string;
  note: string;
}

export interface CaptureDetail extends CaptureSummary {
  highlight_items: CaptureHighlight[];
}

export interface TrailEvent {
  event_id: string;
  knowledge_base: string;
  origin: string;
  kind: string;
  url: string;
  host: string;
  title: string;
  snippet: string;
  agent: string | null;
  task: string | null;
  session_id: string;
  at: string;
  reads: number;
  score: number;
  decision: string;
  reason: string;
  capture_id: string | null;
  uploaded: boolean;
}

export interface TrailSession {
  session_id: string;
  folder: string | null;
  started_at: string;
  ended_at: string;
  topic: string[];
  events: TrailEvent[];
  uploads: TrailEvent[];
}

export interface TrailSchedule {
  days: number[];
  start: string;
  end: string;
}

export interface TrailSettings {
  principal: string;
  collectors: Record<string, boolean>;
  folders: string[];
  never_collect: string[];
  presets: string[];
  paused: boolean;
  paused_until: string | null;
  retention_days: number;
  threshold: number;
  schedule: TrailSchedule | null;
}

export interface AgentSearchResult {
  url: string;
  title: string;
  snippet: string;
  kept: boolean;
}

export interface AgentSearch {
  event_id: string;
  kind: string;
  knowledge_base: string;
  tool: string;
  query: string;
  url: string | null;
  title: string | null;
  agent: string | null;
  session: string | null;
  repo: string | null;
  run: string | null;
  at: string;
  results: AgentSearchResult[];
  kept: number;
  prompt: string | null;
}

export interface AgentFilters {
  agent?: string;
  repo?: string;
  knowledge_base?: string;
  tool?: string;
  query?: string;
  session?: string;
  since?: string;
  until?: string;
  limit?: number;
}
