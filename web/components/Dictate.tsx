"use client";
import { useCallback, useEffect, useRef, useState } from "react";

// Dictation for the chat box: speak and the words are written into the message (the browser's speech recognition,
// Swedish). While it listens, small bars move with your microphone level so you can see you are heard.

type Rec = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  start(): void;
  stop(): void;
  abort(): void;
  onresult: ((e: { resultIndex: number; results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
};
function recClass(): (new () => Rec) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: new () => Rec; webkitSpeechRecognition?: new () => Rec };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

/** Live microphone level as bar heights (0..1), from a separate audio stream (recognition gives no levels). */
function useMicBars(on: boolean, n = 5) {
  const [bars, setBars] = useState<number[]>(() => Array(n).fill(0));
  useEffect(() => {
    if (!on) {
      setBars(Array(n).fill(0));
      return;
    }
    let stream: MediaStream | null = null;
    let ctx: AudioContext | null = null;
    let raf = 0;
    let stopped = false;
    navigator.mediaDevices
      ?.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
      .then((s) => {
        if (stopped) return s.getTracks().forEach((t) => t.stop());
        stream = s;
        ctx = new AudioContext();
        const an = ctx.createAnalyser();
        an.fftSize = 256;
        an.smoothingTimeConstant = 0.6;
        ctx.createMediaStreamSource(s).connect(an);
        const data = new Uint8Array(an.frequencyBinCount);
        let last = 0;
        const tick = (t: number) => {
          raf = requestAnimationFrame(tick);
          if (t - last < 45) return;
          last = t;
          an.getByteFrequencyData(data);
          // speech lives roughly in the lower third of the spectrum: split it into n bands
          const span = Math.floor(data.length / 3 / n);
          setBars(Array.from({ length: n }, (_, i) => {
            let sum = 0;
            for (let k = 0; k < span; k++) sum += data[2 + i * span + k];
            return Math.min(1, sum / span / 170);
          }));
        };
        raf = requestAnimationFrame(tick);
      })
      .catch(() => {});
    return () => {
      stopped = true;
      cancelAnimationFrame(raf);
      stream?.getTracks().forEach((t) => t.stop());
      ctx?.close().catch(() => {});
    };
  }, [on, n]);
  return bars;
}

/** Mic button: dictates into the text via `onText(base + spoken)`; `base` is what was typed before. */
export function DictateButton({ value, onText, disabled }: { value: string; onText: (t: string) => void; disabled?: boolean }) {
  const [on, setOn] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const rec = useRef<Rec | null>(null);
  const base = useRef("");
  const bars = useMicBars(on);
  const [supported, setSupported] = useState(false); // known only in the browser (avoids a hydration mismatch)
  useEffect(() => setSupported(!!recClass()), []);

  const stop = useCallback(() => {
    try {
      rec.current?.stop();
    } catch {}
  }, []);
  useEffect(() => () => rec.current?.abort(), []);

  const start = () => {
    const C = recClass();
    if (!C) return;
    const r = new C();
    r.lang = "sv-SE";
    r.interimResults = true;
    r.continuous = true;
    base.current = value.trim() ? value.trimEnd() + " " : "";
    let final = "";
    r.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) final += t;
        else interim += t;
      }
      const said = (final + interim).replace(/\s+/g, " ").trimStart();
      onText(base.current + (said ? said.charAt(0).toUpperCase() + said.slice(1) : ""));
    };
    r.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") setErr("Mikrofonen är blockerad för sidan.");
      else if (e.error !== "no-speech" && e.error !== "aborted") setErr(`Taligenkänning: ${e.error}`);
    };
    r.onend = () => {
      rec.current = null;
      setOn(false);
    };
    rec.current = r;
    setErr(null);
    try {
      r.start();
      setOn(true);
    } catch {
      rec.current = null;
    }
  };

  if (!supported) return null;
  return (
    <>
      <button
        type="button"
        className={`btn ai-mic ${on ? "on" : ""}`}
        onClick={() => (on ? stop() : start())}
        disabled={disabled && !on}
        aria-pressed={on}
        aria-label={on ? "Sluta diktera" : "Diktera"}
        title={err ?? (on ? "Sluta diktera" : "Diktera – prata så skrivs det")}
      >
        {on ? (
          <span className="mic-bars" aria-hidden>
            {bars.map((b, i) => <span key={i} style={{ transform: `scaleY(${0.18 + b * 0.82})` }} />)}
          </span>
        ) : (
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <rect x="9" y="3" width="6" height="11" rx="3" />
            <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
          </svg>
        )}
      </button>
    </>
  );
}
