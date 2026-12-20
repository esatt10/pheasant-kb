import { API_BASE, api } from "../api/client";
import type { VoiceSession } from "../api/types";

const RELAY_TICKET_PROTOCOL = "pheasant-voice-ticket.";

export function socketUrl(url: string, base: string = API_BASE, page: string = window.location.href): string {
  if (/^wss?:\/\//i.test(url)) return url;
  const resolved = new URL(`${base.replace(/\/$/, "")}${url}`, page);
  resolved.protocol = resolved.protocol === "https:" ? "wss:" : "ws:";
  return resolved.toString();
}

export function socketProtocols(session: VoiceSession): string[] {
  return session.transport === "relay"
    ? ["realtime", `${RELAY_TICKET_PROTOCOL}${session.client_secret}`]
    : ["realtime", `openai-insecure-api-key.${session.client_secret}`];
}

export interface Splice {
  value: string;
  caret: number;
}

export function spliceAtCaret(value: string, start: number, end: number, text: string, separate: boolean): Splice {
  const from = Math.max(0, Math.min(start, value.length));
  const to = Math.max(from, Math.min(end, value.length));
  const before = value.slice(0, from);
  let insert = text;
  if (separate) {
    insert = insert.replace(/^\s+/, "");
    if (before && !/\s$/.test(before) && insert) insert = ` ${insert}`;
  }
  return { value: before + insert + value.slice(to), caret: from + insert.length };
}

export class Resampler {
  private position = 0;
  private last = 0;
  private readonly ratio: number;

  constructor(inputRate: number, outputRate: number) {
    this.ratio = inputRate / outputRate;
  }

  push(input: Float32Array): Float32Array {
    if (input.length === 0) return new Float32Array(0);
    if (this.ratio === 1) return input.slice();
    const out: number[] = [];
    while (this.position < input.length - 1) {
      const index = Math.floor(this.position);
      const fraction = this.position - index;
      const a = index < 0 ? this.last : input[index];
      const b = input[index + 1];
      out.push(a + (b - a) * fraction);
      this.position += this.ratio;
    }
    this.position -= input.length;
    this.last = input[input.length - 1];
    return Float32Array.from(out);
  }
}

export function pcm16Base64(samples: Float32Array): string {
  const bytes = new Uint8Array(samples.length * 2);
  const view = new DataView(bytes.buffer);
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

export function dictationUnsupported(): string | null {
  if (typeof window === "undefined") return "no browser";
  if (!window.isSecureContext) return "Dictation needs HTTPS (or localhost) for microphone access";
  if (!navigator.mediaDevices?.getUserMedia) return "This browser does not offer microphone access";
  if (typeof WebSocket === "undefined" || typeof AudioContext === "undefined") {
    return "This browser cannot stream audio";
  }
  return null;
}

export interface DictationHandlers {
  onText: (text: string, separate: boolean) => void;
  onLive: (session: VoiceSession) => void;
  onError: (message: string) => void;
}

const TAP_WORKLET = `
class PheasantPcmTap extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) this.port.postMessage(channel.slice(0));
    return true;
  }
}
registerProcessor("pheasant-pcm-tap", PheasantPcmTap);
`;

const SEND_INTERVAL_MS = 100;
const DRAIN_MS = 4000;
const MIN_COMMIT_MS = 100;

function isDelta(type: string): boolean {
  return type.endsWith("input_audio_transcription.delta") || type === "transcription.delta";
}

function isCompleted(type: string): boolean {
  return type.endsWith("input_audio_transcription.completed") || type === "transcription.completed";
}

export class Dictation {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private socket: WebSocket | null = null;
  private resampler: Resampler | null = null;
  private pending: Float32Array[] = [];
  private sendTimer: number | null = null;
  private sentSamples = 0;
  private sampleRate = 24000;
  private stopped = false;
  private cancelled = false;
  private draining: (() => void) | null = null;
  private finalItem: string | null = null;
  private readonly seen = new Set<string>();
  private readonly handlers: DictationHandlers;
  private readonly sessionId: string | null;

  constructor(handlers: DictationHandlers, sessionId: string | null = null) {
    this.handlers = handlers;
    this.sessionId = sessionId;
  }

  async start(): Promise<void> {
    const unsupported = dictationUnsupported();
    if (unsupported) throw new Error(unsupported);
    this.context = new AudioContext();
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch (error) {
      this.release();
      const name = (error as { name?: string })?.name;
      throw new Error(
        name === "NotAllowedError" || name === "SecurityError"
          ? "Microphone access was blocked — allow it in the browser to dictate"
          : name === "NotFoundError"
            ? "No microphone was found"
            : `The microphone could not start (${(error as Error)?.message ?? error})`,
      );
    }
    this.stream = stream;
    try {
      if (this.stopped) return this.release();
      const session = await api.voiceSession(this.sessionId);
      if (this.stopped) return this.release();
      this.sampleRate = session.sample_rate || 24000;
      await this.open(session);
      if (this.stopped) {
        this.release();
        this.socket?.close();
        return;
      }
      await this.capture(stream);
      this.handlers.onLive(session);
    } catch (error) {
      this.release();
      if (this.socket && this.socket.readyState <= WebSocket.OPEN) this.socket.close();
      throw error;
    }
  }

  private open(session: VoiceSession): Promise<void> {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(socketUrl(session.websocket_url), socketProtocols(session));
      this.socket = socket;
      let opened = false;
      socket.onopen = () => {
        opened = true;
        resolve();
      };
      socket.onmessage = (event) => this.receive(event.data);
      socket.onerror = () => {
        if (!opened) reject(new Error("The transcription service could not be reached"));
      };
      socket.onclose = (event) => {
        if (!opened) {
          reject(new Error(`The transcription service closed the connection (${event.code})`));
          return;
        }
        this.draining?.();
        if (!this.stopped) {
          this.handlers.onError(
            `Dictation ended: the transcription service closed the connection${event.reason ? ` (${event.reason})` : ""}`,
          );
          this.halt();
        }
      };
    });
  }

  private async capture(stream: MediaStream): Promise<void> {
    const context = this.context;
    if (!context) throw new Error("The audio context was closed");
    this.resampler = new Resampler(context.sampleRate, this.sampleRate);
    const source = context.createMediaStreamSource(stream);
    const sink = context.createGain();
    sink.gain.value = 0;
    sink.connect(context.destination);
    const take = (samples: Float32Array) => {
      if (!this.stopped && this.resampler) this.pending.push(this.resampler.push(samples));
    };
    if (context.audioWorklet) {
      const url = URL.createObjectURL(new Blob([TAP_WORKLET], { type: "application/javascript" }));
      try {
        await context.audioWorklet.addModule(url);
      } finally {
        URL.revokeObjectURL(url);
      }
      const tap = new AudioWorkletNode(context, "pheasant-pcm-tap");
      tap.port.onmessage = (event: MessageEvent<Float32Array>) => take(event.data);
      source.connect(tap);
      tap.connect(sink);
    } else {
      const processor = context.createScriptProcessor(2048, 1, 1);
      processor.onaudioprocess = (event) => take(event.inputBuffer.getChannelData(0).slice(0));
      source.connect(processor);
      processor.connect(sink);
    }
    if (context.state === "suspended") await context.resume();
    this.sendTimer = window.setInterval(() => this.flush(), SEND_INTERVAL_MS);
  }

  private flush(): void {
    if (!this.pending.length || this.socket?.readyState !== WebSocket.OPEN) return;
    const total = this.pending.reduce((sum, chunk) => sum + chunk.length, 0);
    const joined = new Float32Array(total);
    let offset = 0;
    for (const chunk of this.pending) {
      joined.set(chunk, offset);
      offset += chunk.length;
    }
    this.pending = [];
    if (!total) return;
    this.sentSamples += total;
    this.socket.send(JSON.stringify({ type: "input_audio_buffer.append", audio: pcm16Base64(joined) }));
  }

  private receive(data: unknown): void {
    if (this.cancelled) return;
    let event: {
      type?: string;
      item_id?: string;
      delta?: string;
      transcript?: string;
      error?: { message?: string };
    };
    try {
      event = JSON.parse(String(data));
    } catch {
      return;
    }
    const type = String(event.type ?? "");
    const item = String(event.item_id ?? "");
    if (isDelta(type) && event.delta) {
      const first = !this.seen.has(item);
      this.seen.add(item);
      this.handlers.onText(event.delta, first);
    } else if (isCompleted(type)) {
      if (!this.seen.has(item) && event.transcript) this.handlers.onText(event.transcript, true);
      this.seen.add(item);
      if (this.draining && this.finalItem !== null && this.finalItem === item) this.draining();
    } else if (type === "input_audio_buffer.committed" && this.draining && this.finalItem === null) {
      this.finalItem = item || null;
    } else if (type === "error") {
      if (this.stopped) return;
      this.handlers.onError(event.error?.message || "The transcription service reported an error");
      this.halt();
    }
  }

  private release(): void {
    if (this.sendTimer !== null) window.clearInterval(this.sendTimer);
    this.sendTimer = null;
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    void this.context?.close().catch(() => undefined);
    this.context = null;
  }

  cancel(): void {
    this.cancelled = true;
    this.draining = null;
    this.halt();
  }

  private halt(): void {
    this.stopped = true;
    this.release();
    if (this.socket && this.socket.readyState <= WebSocket.OPEN) this.socket.close();
  }

  stop(): void {
    if (this.stopped) return;
    this.stopped = true;
    this.release();
    const socket = this.socket;
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      socket?.close();
      return;
    }
    this.flush();
    if ((this.sentSamples / this.sampleRate) * 1000 < MIN_COMMIT_MS) {
      socket.close();
      return;
    }
    socket.send(JSON.stringify({ type: "input_audio_buffer.commit" }));
    const timer = window.setTimeout(() => this.draining?.(), DRAIN_MS);
    this.draining = () => {
      this.draining = null;
      window.clearTimeout(timer);
      if (socket.readyState <= WebSocket.OPEN) socket.close();
    };
  }
}
