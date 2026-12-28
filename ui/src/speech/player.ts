import { useSyncExternalStore } from "react";
import { readChoices, type SpeechChoices } from "./choices";
import { speechApi, type SpeechItem, type SpeechPart, type SpeechScript } from "./api";

const KEPT = "pheasant.speech";

export interface PlayerState {
  key: string | null;
  script: SpeechScript | null;
  at: number;
  playing: boolean;
  loading: boolean;
  error: string | null;
  choices: SpeechChoices;
}

function kept(): string | null {
  try {
    return window.localStorage.getItem(KEPT);
  } catch {
    return null;
  }
}

let state: PlayerState = {
  key: null,
  script: null,
  at: 0,
  playing: false,
  loading: false,
  error: null,
  choices: readChoices(typeof window === "undefined" ? null : kept()),
};
const listeners = new Set<() => void>();
let item: SpeechItem | null = null;
let audio: HTMLAudioElement | null = null;
let stopper = new AbortController();
let turn = 0;
let clips = new Map<number, Promise<string>>();

function set(change: Partial<PlayerState>) {
  state = { ...state, ...change };
  listeners.forEach((listener) => listener());
}

function forget() {
  stopper.abort();
  stopper = new AbortController();
  clips.forEach((clip) => clip.then((url) => URL.revokeObjectURL(url)).catch(() => undefined));
  clips = new Map();
}

function speaker(): HTMLAudioElement {
  if (!audio) {
    audio = new Audio();
    audio.addEventListener("ended", () => {
      if (state.script && state.at + 1 < state.script.parts.length) void playAt(state.at + 1);
      else stop();
    });
    audio.addEventListener("pause", () => {
      if (!audio?.ended && state.playing && !state.loading) set({ playing: false });
    });
  }
  return audio;
}

function clip(at: number): Promise<string> {
  const script = state.script;
  if (!script || !item) return Promise.reject(new Error("nothing is open"));
  const held = clips.get(at);
  if (held) return held;
  const made = speechApi.clip(item, script.voice, script.parts[at].n, stopper.signal).then((blob) => URL.createObjectURL(blob));
  made.catch(() => clips.delete(at));
  clips.set(at, made);
  return made;
}

async function playAt(at: number) {
  const mine = ++turn;
  speaker().pause();
  set({ at, loading: true, playing: true, error: null });
  try {
    const url = await clip(at);
    if (mine !== turn) return;
    const sound = speaker();
    sound.src = url;
    sound.defaultPlaybackRate = state.choices.speed;
    sound.playbackRate = state.choices.speed;
    await sound.play();
    if (mine !== turn) return;
    set({ loading: false });
    if (state.script && at + 1 < state.script.parts.length) clip(at + 1).catch(() => undefined);
  } catch (error) {
    if (mine !== turn) return;
    const refused = error instanceof DOMException && error.name === "NotAllowedError";
    set({ loading: false, playing: false, error: refused ? "Your browser wants a press first. Press Play." : (error as Error).message });
  }
}

export function start(key: string, asked: SpeechItem) {
  forget();
  const mine = ++turn;
  item = asked;
  speaker().pause();
  set({ key, script: null, at: 0, playing: true, loading: true, error: null });
  speechApi
    .script(asked, state.choices.voice)
    .then((script) => {
      if (mine !== turn) return;
      set({ script });
      void playAt(0);
    })
    .catch((error: Error) => {
      if (mine === turn) set({ loading: false, playing: false, error: error.message });
    });
}

export function stop() {
  turn += 1;
  forget();
  audio?.pause();
  item = null;
  set({ key: null, script: null, at: 0, playing: false, loading: false, error: null });
}

export function toggle() {
  if (!state.key || !item) return;
  if (!state.script) {
    start(state.key, item);
  } else if (state.playing) {
    turn += 1;
    audio?.pause();
    set({ playing: false, loading: false });
  } else if (audio?.src && !audio.ended && audio.currentTime > 0) {
    set({ playing: true, error: null });
    audio.play().catch((error: Error) => set({ playing: false, error: error.message }));
  } else {
    void playAt(state.at);
  }
}

export function step(by: number) {
  if (!state.script) return;
  const to = Math.max(0, Math.min(state.script.parts.length - 1, state.at + by));
  void playAt(to);
}

export function choose(change: Partial<SpeechChoices>) {
  const choices = { ...state.choices, ...change };
  set({ choices });
  try {
    window.localStorage.setItem(KEPT, JSON.stringify(choices));
  } catch {
    return;
  } finally {
    if (audio) audio.playbackRate = choices.speed;
    if (change.voice !== undefined && state.key && item) start(state.key, item);
  }
}

export function partNow(player: PlayerState): SpeechPart | null {
  return player.script?.parts[player.at] ?? null;
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};

export function usePlayer(): PlayerState {
  return useSyncExternalStore(subscribe, () => state);
}
