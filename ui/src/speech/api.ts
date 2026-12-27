import { ApiError, apiBase, request, requestHeaders } from "../api/client";

export type SpeechItem =
  | { kind: "text"; text: string }
  | { kind: "artifact" | "prepared" | "scheduled"; id: string };

export interface SpeechStatus {
  available: boolean;
  reason: string | null;
  blocked: boolean;
  voice: string | null;
  minutes_a_day: number;
  minutes_left: number;
}

export interface SpeechPart {
  n: number;
  text: string;
  shown: string;
  cites: number[];
}

export interface SpeechScript {
  title: string;
  voice: string;
  parts: SpeechPart[];
  characters: number;
  new_characters: number;
  seconds: number;
  cut: boolean;
  note: string;
}

export interface SpeechVoices {
  default: string | null;
  voices: { id: string; name: string; about: string }[];
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const speechApi = {
  status: () => request<SpeechStatus>("/speech"),
  voices: () => request<SpeechVoices>("/speech/voices"),
  script: (item: SpeechItem, voice: string | null) =>
    request<SpeechScript>("/speech/script", post({ ...item, voice })),
  async clip(item: SpeechItem, voice: string, part: number, signal: AbortSignal): Promise<Blob> {
    const response = await fetch(`${apiBase()}/speech`, {
      ...post({ ...item, voice, part }),
      headers: requestHeaders(undefined, true),
      signal,
    });
    if (!response.ok) {
      const said = await response.json().catch(() => null);
      throw new ApiError(String(said?.detail ?? "This could not be read aloud."), response.status, said?.code ?? null, said?.retryable === true);
    }
    return response.blob();
  },
};
