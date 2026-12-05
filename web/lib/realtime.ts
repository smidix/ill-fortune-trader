// ChatGPT realtime voice: the browser talks to OpenAI's Realtime API over WebRTC (audio both ways, the model
// hears you and answers with its own voice, you can interrupt by talking). The bridge mints the short-lived
// client secret (the API key stays on the server) and runs the tools the model calls, with the AI's scoped token,
// so every order still goes through the rules. See bridge/app/realtime.py.

export type RTState = "connecting" | "listening" | "thinking" | "speaking";

export interface RTHandlers {
  onState: (s: RTState) => void;
  onUser: (text: string) => void; // what you said (transcribed)
  onAssistant: (text: string) => void; // the answer so far (transcript of the spoken audio)
  onTool: (name: string | null, args?: Record<string, unknown>) => void;
  onLatency: (seconds: number) => void; // from end of your speech to the first sound of the answer
  onTurn?: (role: "user" | "assistant", text: string) => void; // a finished utterance (kept as a conversation)
  onError: (message: string) => void;
}

export interface RTInfo {
  available: boolean;
  model: string;
  voices: string[];
  settings: { enabled: boolean; voice: string };
}

let info: Promise<RTInfo | null> | null = null;
/** Whether realtime voice can be used (OPENAI_API_KEY on the server and switched on). Cached; `fresh` re-reads. */
export function realtimeInfo(fresh = false): Promise<RTInfo | null> {
  if (!info || fresh) info = fetch("/api/bridge/ai/realtime").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  return info;
}

export class RealtimeCall {
  private pc: RTCPeerConnection | null = null;
  private dc: RTCDataChannel | null = null;
  private mic: MediaStream | null = null;
  private audio: HTMLAudioElement;
  private ctx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private buf: Uint8Array<ArrayBuffer> | null = null;
  private answer = "";
  private stoppedAt = 0;
  private closed = false;
  private speaking = false;
  private model: string | null = null;

  constructor(private h: RTHandlers) {
    this.audio = new Audio();
    this.audio.autoplay = true;
    (this.audio as HTMLAudioElement & { playsInline?: boolean }).playsInline = true;
  }

  /** Call inside the tap that starts the call (microphone permission and audio playback need a user gesture). */
  async start() {
    this.h.onState("connecting");
    try {
      this.mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch {
      throw new Error("Mikrofonen är blockerad. Tillåt mikrofon för sidan i webbläsarens inställningar.");
    }
    const s = await fetch("/api/bridge/ai/realtime/session", { method: "POST" });
    const sess = await s.json().catch(() => ({}));
    if (!s.ok) throw new Error(sess.detail ?? sess.message ?? `Kunde inte starta realtidsrösten (${s.status}).`);
    this.model = sess.model ?? null;
    if (this.closed) return;

    const pc = new RTCPeerConnection();
    this.pc = pc;
    pc.ontrack = (e) => {
      const stream = e.streams[0];
      this.audio.srcObject = stream;
      this.audio.play().catch(() => {});
      try {
        const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
        if (AC) {
          this.ctx = new AC();
          this.analyser = this.ctx.createAnalyser();
          this.analyser.fftSize = 256;
          this.buf = new Uint8Array(this.analyser.frequencyBinCount);
          this.ctx.createMediaStreamSource(stream).connect(this.analyser); // level only; playback is the <audio>
        }
      } catch {}
    };
    pc.onconnectionstatechange = () => {
      if (!this.closed && (pc.connectionState === "failed" || pc.connectionState === "disconnected")) {
        this.h.onError("Anslutningen till realtidsrösten bröts.");
      }
    };
    this.mic.getTracks().forEach((t) => pc.addTrack(t, this.mic!));
    const dc = pc.createDataChannel("oai-events");
    this.dc = dc;
    dc.onmessage = (e) => this.onEvent(JSON.parse(e.data));
    dc.onopen = () => this.h.onState("listening");

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    const r = await fetch("https://api.openai.com/v1/realtime/calls", {
      method: "POST",
      body: offer.sdp,
      headers: { Authorization: `Bearer ${sess.client_secret}`, "Content-Type": "application/sdp" },
    });
    if (!r.ok) throw new Error(`OpenAI svarade ${r.status}: ${(await r.text()).slice(0, 200)}`);
    await pc.setRemoteDescription({ type: "answer", sdp: await r.text() });
  }

  /** 0..1 loudness of the AI's voice right now (for the orb). */
  level(): number {
    if (!this.speaking) return 0;
    if (!this.analyser || !this.buf) return 0.5; // no audio graph (some browsers): treat as audible while it talks
    this.analyser.getByteTimeDomainData(this.buf);
    let sum = 0;
    for (let i = 0; i < this.buf.length; i++) {
      const v = (this.buf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.min(1, Math.sqrt(sum / this.buf.length) * 4);
  }

  /** Stop the AI mid-answer (it then listens again). */
  interrupt() {
    this.send({ type: "response.cancel" });
    this.send({ type: "output_audio_buffer.clear" });
  }

  setMuted(muted: boolean) {
    this.mic?.getAudioTracks().forEach((t) => (t.enabled = !muted));
  }

  stop() {
    this.closed = true;
    try {
      this.dc?.close();
      this.pc?.getSenders().forEach((s) => s.track?.stop());
      this.pc?.close();
    } catch {}
    this.mic?.getTracks().forEach((t) => t.stop());
    this.audio.srcObject = null;
    this.ctx?.close().catch(() => {});
    this.pc = null;
    this.dc = null;
  }

  /** Token usage of each answer → the bridge prices it (Inställningar → Förbrukning). */
  private report(kind: "response" | "transcription", usage: unknown) {
    fetch("/api/bridge/usage/realtime", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, model: this.model, usage }),
    }).catch(() => {});
  }

  private send(ev: Record<string, unknown>) {
    if (this.dc?.readyState === "open") this.dc.send(JSON.stringify(ev));
  }

  private async runTool(callId: string, name: string, args: string) {
    let parsed: Record<string, unknown> = {};
    try {
      parsed = JSON.parse(args || "{}");
    } catch {}
    this.h.onTool(name, parsed);
    let output: unknown;
    try {
      const r = await fetch("/api/bridge/ai/realtime/tool", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, arguments: args }),
      });
      output = await r.json();
    } catch (e) {
      output = { error: "ERROR", message: (e as Error).message };
    }
    this.h.onTool(null);
    this.send({ type: "conversation.item.create", item: { type: "function_call_output", call_id: callId, output: JSON.stringify(output) } });
    this.send({ type: "response.create" });
  }

  private onEvent(ev: { type: string; [k: string]: unknown }) {
    const t = ev.type;
    if (t === "input_audio_buffer.speech_started") {
      this.h.onState("listening");
      this.h.onUser("…");
    } else if (t === "input_audio_buffer.speech_stopped") {
      this.stoppedAt = performance.now();
      this.h.onState("thinking");
    } else if (t === "conversation.item.input_audio_transcription.completed") {
      const said = String(ev.transcript ?? "").trim();
      if (ev.usage) this.report("transcription", ev.usage);
      this.h.onUser(said);
      if (said) this.h.onTurn?.("user", said);
    } else if (t === "response.output_audio_transcript.done" || t === "response.audio_transcript.done") {
      const said = String(ev.transcript ?? this.answer).trim();
      if (said) this.h.onTurn?.("assistant", said);
    } else if (t === "response.created") {
      this.answer = "";
    } else if (t === "response.output_audio_transcript.delta" || t === "response.audio_transcript.delta") {
      this.answer += String(ev.delta ?? "");
      this.h.onAssistant(this.answer);
    } else if (t === "output_audio_buffer.started") {
      this.speaking = true;
      if (this.stoppedAt) this.h.onLatency((performance.now() - this.stoppedAt) / 1000);
      this.stoppedAt = 0;
      this.h.onState("speaking");
    } else if (t === "output_audio_buffer.stopped" || t === "output_audio_buffer.cleared") {
      this.speaking = false;
      this.h.onState("listening");
    } else if (t === "response.done") {
      const usage = (ev.response as { usage?: unknown } | undefined)?.usage;
      if (usage) this.report("response", usage);
    } else if (t === "response.function_call_arguments.done") {
      void this.runTool(String(ev.call_id), String(ev.name), String(ev.arguments ?? "{}"));
    } else if (t === "error") {
      const err = ev.error as { message?: string } | undefined;
      // cancelling when nothing is playing is harmless
      if (!/no active response|cancel/i.test(err?.message ?? "")) this.h.onError(err?.message ?? "Fel i realtidsrösten.");
    }
  }
}
