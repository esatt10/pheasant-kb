import { API_BASE, ApiError, inKnowledgeBase, qs, request, requestHeaders } from "./client";

export interface MediaBox {
  text: string;
  box: [number, number, number, number];
}

export interface SponsorMark {
  mark: "skipped" | "marked" | "ask" | "kept" | string;
  sponsor?: string;
  certainty?: number | null;
  by?: string;
}

export interface SaidRow {
  start_ms: number;
  end_ms: number;
  text: string;
  speaker?: string | null;
}

export interface MediaPlace {
  kind: "page" | "slide" | "picture" | "moment" | "recording" | string;
  n?: number;
  page?: number;
  pages?: number[];
  start_ms?: number;
  end_ms?: number;
  time?: string;
  still?: string;
  preview?: string;
  play?: string;
  link?: string;
  label?: string;
  said?: SaidRow[];
  shown?: string;
  seen?: string;
  service?: string;
  sponsor?: SponsorMark;
  boxes?: MediaBox[];
}

export interface MediaUnit extends MediaPlace {
  chunk_id: string;
  text: string;
  regions?: MediaBox[];
  about?: boolean;
}

export interface SponsorSegment {
  start_ms: number;
  end_ms: number;
  sponsor: string;
  certainty: number | null;
  mark: string;
  by: string;
}

export interface MediaProgress {
  state: string;
  reason: string | null;
  done: number;
  total: number | null;
  duration_ms: number | null;
  pages: number | null;
  estimate_dollars: number;
  spent_dollars: number;
  next_try_at: string | null;
}

export interface LinkNote {
  id: string;
  at_ms: number;
  text: string;
  noted_by: string;
  origin?: string;
}

export interface MediaRecord {
  document: { id: string; source: string; path: string; name: string };
  kind: string | null;
  read: boolean;
  reading: MediaProgress | null;
  units: MediaUnit[];
  total: number;
  offset: number;
  sponsors: SponsorSegment[];
  play: string | null;
  duration_ms?: number;
  service?: string;
  language?: string;
  speakers?: number | string;
  notes?: string[] | string;
  link?: {
    url: string;
    site: string;
    kind: string;
    title: string;
    channel: string;
    duration_ms: number | null;
    embed: string | null;
    problem: string;
    notes: LinkNote[];
  };
  pages?: { document: string; url: string; title: string; path?: string; source?: string }[];
  videos?: { url: string; title?: string; duration_ms?: number; state: string; document: string | null }[];
}

export interface VideoOffer {
  address?: string;
  url: string;
  title: string;
  site: string;
  outcome: "full_record" | "captions" | "link_card" | "cannot";
  says: string;
  searchable?: string;
  duration_ms?: number | null;
  estimate: { minutes: number; dollars: number; exact: boolean } | null;
  pages?: { document: string; url: string; title: string }[];
}

export interface FoundVideos {
  knowledge_base: string;
  page_videos: "list" | "read_allowed";
  videos: VideoOffer[];
  unreached: VideoOffer[];
}

export interface MediaGroup {
  says: string;
  waiting: string;
  measuring: boolean;
  read: number;
  saving: number;
  files: number;
  read_ms: number;
  total_ms: number;
  unreadable: number;
  needs_approval: boolean;
  approval_dollars: number;
  waiting_dollars: number;
  spent_dollars: number;
}

export interface MediaFile extends MediaProgress {
  document: string;
  source: string;
  path: string;
  kind: string;
}

export interface MediaStatus extends MediaGroup {
  knowledge_base: string;
  on: boolean;
  pages: string;
  recordings: string;
  ask_above_dollars: number;
  sources: (MediaGroup & {
    source: string;
    label: string;
    choices: { needs_speakers: boolean; sponsors: string };
  })[];
  files_not_read: MediaFile[];
  services: Record<string, { service: string; connected: boolean; does: string }>;
}

const send = (method: string, body: unknown, base?: string) => ({
  method,
  body: JSON.stringify(body),
  ...inKnowledgeBase(base),
});

export const media = {
  record: (document: string, base?: string) =>
    request<MediaRecord>(`/media/record${qs({ document })}`, inKnowledgeBase(base)),
  still: async (document: string, name: string, base?: string): Promise<string> => {
    const response = await fetch(`${API_BASE}/media/still${qs({ document, name })}`, {
      headers: requestHeaders(inKnowledgeBase(base).headers),
    });
    if (!response.ok) throw new ApiError("The picture could not be loaded.", response.status);
    return URL.createObjectURL(await response.blob());
  },
  playLink: async (document: string, base?: string) => {
    const link = await request<{ url: string; mime_type: string; expires_at: string }>(
      "/media/play-links",
      send("POST", { document }, base),
    );
    return { ...link, url: `${API_BASE}${link.url}` };
  },
  settings: (base?: string) =>
    request<{ settings: { online_video: string; page_videos: string } }>("/media/settings", inKnowledgeBase(base)),
  status: (source?: string) => request<MediaStatus>(`/media/status${qs({ source_name: source })}`),
  approve: (most_dollars: number, source_name?: string) =>
    request<MediaStatus>("/media/approve", send("POST", { most_dollars, source_name })),
  retry: (document: string) => request<unknown>("/media/retry", send("POST", { document })),
  mark: (document: string, start_ms: number, end_ms: number, verdict: "ad" | "not_an_ad", base?: string) =>
    request<unknown>("/media/sponsors", send("POST", { document, start_ms, end_ms, verdict }, base)),
  source: (name: string, choice: { needs_speakers?: boolean; sponsors?: string }) =>
    request<unknown>(`/media/sources/${encodeURIComponent(name)}`, send("PUT", choice)),
  note: (document: string, at_ms: number, text: string, base?: string) =>
    request<unknown>("/media/links/notes", send("POST", { document, at_ms, text }, base)),
  dropNote: (document: string, id: string, base?: string) =>
    request<unknown>(`/media/links/notes/${encodeURIComponent(id)}${qs({ document })}`, {
      method: "DELETE",
      ...inKnowledgeBase(base),
    }),
  google: (document: string, base?: string) =>
    request<unknown>("/media/links/google", send("POST", { document }, base)),
  found: () => request<FoundVideos>("/media/found"),
  takeFound: (urls: string[], dismiss = false) =>
    request<unknown>("/media/found", send("POST", { urls, dismiss })),
};
