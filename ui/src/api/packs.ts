import { placeBody, type LeftOut, type NextStep } from "../packs/words";
import { ApiError, request, requestHeaders } from "./client";

export interface PackReport {
  knowledge_base: string;
  status: string;
  code?: string;
  documents: number;
  parts: { source: string; knowledge_base: string; type: string; documents: number; included: boolean }[];
  left_out: LeftOut[];
  unavailable: string[];
  next: NextStep | null;
  guard?: { checked: boolean; held: number | null };
  recall?: string;
  meaning_behind?: { source: string; passages: number; reason: string | null }[];
}

export interface PackVersion {
  digest: string;
  name: string;
  bytes: number;
  signer: string;
  encrypted: boolean;
  documents: number;
  created_at: string;
  available: boolean;
  download: string;
}

export interface InspectedPack {
  digest: string;
  name: string;
  description: string | null;
  publisher: string | null;
  created: string;
  bytes: number;
  encrypted: boolean;
  private: boolean;
  partial: boolean;
  counts: { documents?: number; passages?: number };
  sources: { name: string; type: string; documents: number; section: string | null; status: string }[];
  signer: { fingerprint: string; publisher: string | null; trust: string };
  skipped: string[];
  status: string;
  code?: string;
  already_open?: string | null;
  model?: { usable: boolean; match: boolean; passages: number; to_embed: number; cost_usd?: number | null };
  terms: { licence?: string; onward?: boolean; ends_at?: string; at_end?: string };
  version?: number | null;
  update_for?: string[];
  changed?: number;
  removed?: number;
  next: NextStep;
}

export type OpenMode = "copy" | "mount" | "subscribe";

export interface OpenChoice {
  pack: string;
  name?: string;
  again?: boolean;
  mode: OpenMode;
  index?: "region" | "pack";
  feed?: string;
  updates?: "auto" | "manual";
}

export interface NoteFlag {
  kind: string;
  item: string;
  reason: string;
  path: string | null;
  version: number | null;
}

export interface HeldVersion {
  version: number;
  digest: string;
  held_at: string;
  current: boolean;
}

export interface OpenedPack {
  status: string;
  mode: OpenMode;
  publisher: string | null;
  version?: number | null;
  latest_version?: number | null;
  updates?: "auto" | "manual" | null;
  feed?: string | null;
  checked_at?: string | null;
  index?: string;
  ends_at?: string | null;
  at_end?: string | null;
  redaction?: { version?: number; documents?: number; at: string } | null;
  problem?: string | null;
  needs_review?: NoteFlag[];
  versions?: HeldVersion[];
  next: NextStep | null;
}

export interface PublishedVersion {
  version: number;
  digest: string;
  bytes: number;
  update_bytes: number | null;
  created_at: string;
  available: boolean;
}

export interface PublishedPack {
  version: number;
  ends_at: string | null;
  at_end: string | null;
  redactions: number;
  channel: string;
  versions: PublishedVersion[];
}

export interface PackVersions {
  published: PublishedPack | null;
  opened: OpenedPack | null;
}

export interface PublishChoice extends ExportOptions {
  ends_at?: string;
  at_end?: "lock" | "frozen";
  confirm?: boolean;
}

export type VersionAction = { action: "check" } | { action: "update"; pack?: string; accept_worse?: boolean } | { action: "rollback"; version?: number } | { action: "keep_note"; item: string };

export interface PackRequest {
  source: string;
  knowledge_base: string;
  audience: string;
  status: string;
  requested_by: string | null;
}

export type SharingChoice = "auto" | "yes" | "no";

export interface SourceShare {
  setting: SharingChoice;
  allowed: boolean;
  reason: string;
  changeable: boolean;
}

export interface SourcePart {
  source: string;
  type: string;
  sharing: { pack: SourceShare; serve: SourceShare };
  copy?: { status: string; from_pack: string | null; next: NextStep | null };
}

export interface Portability {
  status: string;
  parts: SourcePart[];
  pack?: { status: string };
  next: NextStep | null;
}

export interface ExportOptions {
  recipients?: string[];
  vectors?: boolean;
  onward?: boolean;
  wait_for_meaning?: boolean;
  licence?: string;
}

const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const within = (kb: string) => ({ headers: { "x-pheasant-knowledge-base": kb } });
const post = (body: unknown) => ({ method: "POST", ...unbound, body: JSON.stringify(body) });
const base = (kb: string) => `/knowledge-bases/${encodeURIComponent(kb)}/packs`;

export const packs = {
  preview: (kb: string, options: ExportOptions) => request<PackReport>(base(kb), post({ ...options, preview: true })),
  start: (kb: string, options: ExportOptions) => request<{ job_id: string }>(base(kb), post(options)),
  versions: (kb: string) => request<{ packs: PackVersion[] }>(base(kb), unbound),
  ask: (kb: string, options: ExportOptions) => request<{ asked: number }>(`${base(kb)}/requests`, post(options)),
  portability: (kb: string) =>
    request<{ portability: Portability }>(`/knowledge-bases/${encodeURIComponent(kb)}`, unbound).then((found) => found.portability),
  share: (kb: string, source: string, wanted: { pack?: SharingChoice; serve?: SharingChoice }) =>
    request<unknown>(`/sources/${encodeURIComponent(source)}/sharing`, { method: "PUT", ...within(kb), body: JSON.stringify(wanted) }),
  attach: (kb: string, source: string, place: string) =>
    request<unknown>(`/sources/${encodeURIComponent(source)}/attach`, {
      method: "POST",
      ...within(kb),
      body: JSON.stringify(placeBody(place)),
    }),
  confirm: (kb: string, source: string) =>
    request<unknown>(`/sources/${encodeURIComponent(source)}/attach/confirm`, { method: "POST", ...within(kb) }),
  requests: () => request<{ to_decide: PackRequest[]; asked: PackRequest[] }>("/knowledge-bases/packs/requests", unbound),
  decide: (source: string, audience: string, agree: boolean) =>
    request<unknown>("/knowledge-bases/packs/requests", post({ source, audience, agree })),
  address: () => request<{ address: string; signing_fingerprint: string }>("/knowledge-bases/packs/address", unbound),
  inspectAgain: (digest: string) =>
    request<InspectedPack>(`/knowledge-bases/packs/inspect?pack=${encodeURIComponent(digest)}`, { method: "POST", ...unbound }),
  inspect: async (file: File): Promise<InspectedPack> => {
    const form = new FormData();
    form.append("file", file);
    const response = await fetch(`${import.meta.env.VITE_PHEASANT_API_BASE ?? "/api"}/knowledge-bases/packs/inspect`, {
      method: "POST",
      headers: requestHeaders({ "x-pheasant-knowledge-base": "" }, false),
      body: form,
    });
    const body = await response.json().catch(() => null);
    if (!response.ok) {
      throw new ApiError(String(body?.detail ?? `${response.status} ${response.statusText}`), response.status, body?.code ?? null);
    }
    return body as InspectedPack;
  },
  trust: (pack: string, fingerprint: string) =>
    request<unknown>("/knowledge-bases/packs/signers", post({ pack, fingerprint })),
  open: (choice: OpenChoice) => request<{ job_id?: string; knowledge_base: string }>("/knowledge-bases/packs/open", post(choice)),
  held: (kb: string) => request<PackVersions>(`/knowledge-bases/${encodeURIComponent(kb)}/versions`, unbound),
  act: (kb: string, action: VersionAction) =>
    request<{ job_id?: string }>(`/knowledge-bases/${encodeURIComponent(kb)}/versions`, post(action)),
  follow: (kb: string, changes: { updates?: "auto" | "manual"; feed?: string }) =>
    request<OpenedPack>(`/knowledge-bases/${encodeURIComponent(kb)}/versions`, { method: "PATCH", ...unbound, body: JSON.stringify(changes) }),
  publish: (kb: string, choice: PublishChoice) =>
    request<{ job_id: string }>(`/knowledge-bases/${encodeURIComponent(kb)}/publish`, post(choice)),
  redact: (kb: string, source: string, documents: string[]) =>
    request<{ same_text: { source: string; path: string }[]; next: NextStep | null }>(`/knowledge-bases/${encodeURIComponent(kb)}/redact`, post({ source, documents })),
  download: async (version: PackVersion): Promise<void> => {
    const response = await fetch(`${import.meta.env.VITE_PHEASANT_API_BASE ?? "/api"}${version.download}`, {
      headers: requestHeaders({ "x-pheasant-knowledge-base": "" }, false),
    });
    if (!response.ok) throw new ApiError(`${response.status} ${response.statusText}`, response.status);
    const name = /filename="?([^";]+)"?/.exec(response.headers.get("content-disposition") ?? "")?.[1] ?? `${version.name}.pkpack`;
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },
};
