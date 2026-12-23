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
  terms: { licence?: string; onward?: boolean };
  next: NextStep;
}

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
  open: (pack: string, name?: string, again = false) =>
    request<{ job_id: string; knowledge_base: string }>("/knowledge-bases/packs/open", post({ pack, name: name || null, again })),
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
