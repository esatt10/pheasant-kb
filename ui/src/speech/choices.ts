export const SPEEDS = [0.75, 1, 1.25, 1.5, 2] as const;

export interface SpeechChoices {
  speed: number;
  voice: string | null;
  readAnswers: boolean;
}

export function readChoices(raw: string | null): SpeechChoices {
  const first: SpeechChoices = { speed: 1, voice: null, readAnswers: false };
  try {
    const held = JSON.parse(raw ?? "{}") as Partial<SpeechChoices>;
    return {
      speed: (SPEEDS as readonly number[]).includes(held.speed ?? 0) ? (held.speed as number) : first.speed,
      voice: typeof held.voice === "string" ? held.voice : null,
      readAnswers: held.readAnswers === true,
    };
  } catch {
    return first;
  }
}
