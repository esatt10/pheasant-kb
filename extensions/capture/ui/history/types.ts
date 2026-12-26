export type Voice = "you" | "assistant" | "tool" | "other" | "product";

export interface Named {
  id: string | null;
  name: string | null;
}

export interface Turn {
  kind: "turn";
  id: string;
  at: string;
  voice: Voice;
  said: string;
  speaker: string;
  model: string | null;
  text: string;
  cut: boolean;
  exchange: number;
  product: string;
  product_name: string;
  conversation: { id: string; title: string | null };
  channel: Named;
  session: { id: string; guessed: boolean };
  topics: { id: string; name: string; set_by?: string }[];
  mark: "confirmed" | "wrong" | null;
  may_be_pasted: boolean;
  masked: string[];
}

export interface Change {
  kind: "change";
  id: string;
  at: string;
  action: string;
  object: string;
  object_id: string;
  made_by: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  can_undo: boolean;
  undone: boolean;
}

export type Entry = Turn | Change;

export interface Page<T> {
  view: string;
  items: T[];
  count: number;
  next: string | null;
  suggestions?: Suggestion[];
}

export interface Group {
  id: string;
  product: string;
  product_name: string;
  kind: string;
  kind_name: string;
  name: string;
  guessed: boolean;
  newest_at: string | null;
  conversations: number;
}

export interface Channel {
  id: string;
  name: string;
  named_by: string;
  also_known_as: string[];
  revision: number;
  newest_at: string | null;
  conversations: number;
  exchanges: number;
  groups: Group[];
}

export interface Suggestion {
  id: string;
  channels: { id: string; name: string; revision: number }[];
  shared: number;
  says: string;
}

export interface Session {
  id: string;
  number: number;
  conversation: { id: string; title: string | null };
  channel: Named;
  product: string;
  product_name: string;
  started_at: string;
  ended_at: string;
  exchanges: number;
  guessed: boolean;
  says: string;
}

export interface Topic {
  id: string;
  name: string;
  also_known_as: string[];
  revision: number;
  suggested: boolean;
  says: string;
  exchanges: number;
  conversations: number;
  newest_at: string | null;
}

export interface Product {
  id: string;
  name: string;
  way: "live" | "import";
  state: "off" | "paused" | "gap" | "on";
  on: boolean;
  newest_at: string | null;
  gap: boolean;
  gap_says: string | null;
  import_due: boolean;
  remind_every_days: number | null;
  unread_fields: Record<string, number>;
  conversations: number;
  exchanges: number;
}

export interface Settings {
  products: Record<string, boolean>;
  paused: boolean;
  left_out: string[];
  other_people: string[];
  tool_output: boolean;
  retention_days: number | null;
  session_gap_minutes: number;
  agent_address: boolean;
  agent_card: string | null;
  reminders: Record<string, number | null>;
  bundle_folder: string | null;
}

export interface Products {
  products: Product[];
  settings: Settings;
  available: boolean;
  knowledge_base: string | null;
}

export interface Conversation {
  id: string;
  title: string;
  titled_by: string;
  also_known_as: string[];
  revision: number;
  product: string;
  product_name: string;
  channel: Named;
  routes: string[];
  guessed: boolean;
  exchanges: number;
  started_at: string;
  last_at: string;
  turns: Turn[];
  tools: Record<string, { name: string; target: string | null; worked: boolean | null; at: string }[]>;
  next: string | null;
}

export interface Import {
  id: string;
  product: string;
  product_name: string;
  name: string;
  state: "preview" | "held" | "storing" | "stored" | "failed";
  says: string;
  counts: {
    names_changed?: { kind: string; here: string; in_file: string }[];
    names_changed_count?: number;
    from?: string | null;
    to?: string | null;
    missing?: number;
  };
}

export interface Line {
  turn: string;
  text: string;
  speaker: string;
  at: string;
  conversation: { id: string; title: string | null };
}

export interface Patterns {
  products: { id: string; name: string; exchanges: number; conversations: number }[];
  asked_again: { times: number; products: number; last_at: string; asked: Line[] }[];
  disagreed: { about: string | null; lines: Line[] }[];
  never_confirmed: (Line & { times: number })[];
}

export interface Removed {
  would_remove?: Record<string, number>;
  removed?: Record<string, number>;
}
