"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { streamChat, toolLabel } from "@/lib/aiStream";
import type { AIProviderId } from "@/lib/types";
import { bestBrowserVoice, createSpeaker, primeAudio, speechLevel, stopSpeech } from "@/lib/speech";
import { RealtimeCall, realtimeInfo } from "@/lib/realtime";
import { playCallEnd, playCallStart } from "@/lib/sounds";
import { Lyrics } from "./Lyrics";
import { IconMic, IconPhoneOff, IconPlus, IconX } from "./Icons";
import { VoiceOrb } from "./VoiceOrb";

// Voice conversation with the AI assistant, available on every page as a floating widget.
// Same AI, tools and rules as the chat (it is a normal conversation, visible under AI). Speech-to-text and
// text-to-speech are the browser's own (Web Speech API, sv-SE). Loop: listen -> send -> read aloud -> listen.

type State = "idle" | "listening" | "thinking" | "speaking" | "paused" | "unsupported";
type Recognition = {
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

const KEY = "voice-conversation";
const STATUS: Record<State, string> = {
  idle: "Röstassistent",
  listening: "Lyssnar…",
  thinking: "Tänker…",
  speaking: "Pratar",
  paused: "Pausad – tryck för att prata",
  unsupported: "Röst stöds inte i den här webbläsaren",
};

function recognitionClass(): (new () => Recognition) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}
const supported = () => !!recognitionClass() && "speechSynthesis" in window;
/** Listening while the AI talks (to let you interrupt): desktop browsers. iOS stops playback when the mic opens. */
const canBarge = () => !/iPhone|iPad|iPod/.test(navigator.userAgent) && !(navigator.maxTouchPoints > 1 && /Macintosh/.test(navigator.userAgent));

/** Call inside the tap that starts a call: iOS only lets audio and speech start inside a user gesture. */
const primeSpeech = primeAudio;

/** Markdown-ish answer -> something that sounds right read aloud. */
export function forSpeech(text: string): string {
  return text
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/^\s*\|.*\|\s*$/gm, " ")
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/[*_`#>]+/g, "")
    .replace(/^\s*([-•]|\d+[.)])\s+/gm, "")
    .replace(/(\d)\.(\d)/g, "$1,$2") // Swedish decimal comma, so "4027.50" isn't read as two sentences
    .replace(/,00\b/g, "")
    .replace(/_/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

/** Open the widget (and start talking), optionally in a given chat conversation. */
export function openVoice(conversationId?: string | null, provider?: AIProviderId) {
  primeSpeech();
  playCallStart();
  window.dispatchEvent(new CustomEvent("voice-open", { detail: { conversationId: conversationId ?? undefined, provider } }));
}

export function VoiceWidget() {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState<State>("idle");
  const [heard, setHeard] = useState("");
  const [reply, setReply] = useState("");
  const [doing, setDoing] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [conv, setConv] = useState<string | null>(null);
  const provider = useRef<AIProviderId | undefined>(undefined);
  const active = useRef(false);
  const rec = useRef<Recognition | null>(null);
  const misses = useRef(0);
  const voice = useRef<SpeechSynthesisVoice | null>(null);
  const convRef = useRef<string | null>(null);
  convRef.current = conv;

  useEffect(() => {
    try {
      setConv(localStorage.getItem(KEY));
    } catch {}
    const pick = () => (voice.current = bestBrowserVoice());
    pick();
    window.speechSynthesis?.addEventListener?.("voiceschanged", pick);
    return () => window.speechSynthesis?.removeEventListener?.("voiceschanged", pick);
  }, []);

  // keep the phone's screen on during a call
  useEffect(() => {
    if (!open) return;
    let lock: { release: () => Promise<void> } | null = null;
    const nav = navigator as unknown as { wakeLock?: { request: (t: string) => Promise<{ release: () => Promise<void> }> } };
    nav.wakeLock?.request("screen").then((l) => (lock = l)).catch(() => {});
    return () => {
      lock?.release().catch(() => {});
    };
  }, [open]);

  const remember = (id: string | null) => {
    setConv(id);
    try {
      if (id) localStorage.setItem(KEY, id);
      else localStorage.removeItem(KEY);
    } catch {}
  };

  const listenRef = useRef<(prefix?: string) => void>(() => {});
  const speakingText = useRef(""); // what is being read aloud now: the barge-in listener ignores its own echo
  // seconds from "done talking" to the AI's first words, and to the first spoken word
  const [lag, setLag] = useState<{ ai: number; total: number } | null>(null);

  /** The next piece of `text` (from `from`) that can be read aloud now: up to the last finished sentence, or – before
   *  anything has been said – the first clause, so reading starts as early as possible. */
  const nextChunk = (text: string, from: number, first: boolean, final: boolean): number => {
    if (final) return text.length;
    const rest = text.slice(from);
    let end = -1;
    for (const m of rest.matchAll(/[.!?…]["”)]?\s/g)) end = (m.index ?? 0) + m[0].length;
    if (end < 0 && first) {
      const c = rest.match(/^.{18,}?[,;:–—]\s/);
      if (c) end = c[0].length;
    }
    return end < 0 ? from : from + end;
  };

  const gen = useRef(0); // the current turn; an interrupted one keeps streaming in the background but stays silent
  const turn = useCallback(async (text: string) => {
    const my = ++gen.current;
    const mine = () => gen.current === my;
    const t0 = performance.now();
    let tText = 0;
    setState("thinking");
    setReply("");
    setDoing(null);
    setLag(null);
    // read aloud while the answer streams in
    const speaker = createSpeaker(voice.current, () => {
      if (!active.current || !mine()) return;
      setState("speaking");
      const now = performance.now();
      setLag({ ai: ((tText || now) - t0) / 1000, total: (now - t0) / 1000 });
      if (canBarge()) startBargeRef.current();
    });
    let said = 0;
    let spoken = "";
    const say = (piece: string) => {
      const t = piece.trim();
      if (!t || !mine()) return;
      spoken += " " + t;
      speakingText.current = spoken;
      speaker.push(t);
    };
    const textOf = (parts: { type: string; text?: string }[]) => parts.filter((p) => p.type === "text").map((p) => p.text).join(" ");
    const res = await streamChat({ message: text, conversation_id: convRef.current, provider: provider.current, voice: true }, (ev, parts) => {
      if (ev.type === "conversation") remember(ev.id);
      else if (!mine()) return;
      else if (ev.type === "tool") setDoing(toolLabel(ev.name, ev.input));
      else if (ev.type === "text") {
        if (!tText) tText = performance.now();
        const full = forSpeech(textOf(parts));
        setReply(full);
        const upTo = nextChunk(full, said, said === 0, false);
        if (upTo > said) {
          say(full.slice(said, upTo));
          said = upTo;
        }
      }
    });
    if (res.conversationId) remember(res.conversationId);
    if (!mine()) return; // interrupted: the user is already talking again
    setDoing(null);
    if (res.error || !res.text) {
      const msg = res.error ? `Något gick fel. ${res.error}` : "Jag fick inget svar.";
      setReply(msg);
      say(msg);
    } else {
      const full = forSpeech(res.text);
      say(full.slice(said));
    }
    speaker.end();
    if (!active.current) return stopSpeech();
    await speaker.done;
    if (!mine()) return;
    speakingText.current = "";
    stopBarge();
    if (active.current) listenRef.current();
  }, []);

  // ---- talking over the AI interrupts it, like in a real conversation ----------------------------------
  const barge = useRef<Recognition | null>(null);
  const stopBarge = () => {
    try {
      barge.current?.abort();
    } catch {}
    barge.current = null;
  };
  const startBargeRef = useRef<() => void>(() => {});
  const startBarge = useCallback(() => {
    const C = recognitionClass();
    if (!C || barge.current || !active.current) return;
    const r = new C();
    r.lang = "sv-SE";
    r.interimResults = true;
    r.continuous = true;
    const norm = (t: string) => t.toLowerCase().replace(/[^a-zåäö0-9 ]/g, " ").split(/\s+/).filter((w) => w.length > 1);
    r.onresult = (e) => {
      let heard = "";
      for (let i = 0; i < e.results.length; i++) heard += e.results[i][0].transcript + " ";
      const own = new Set(norm(speakingText.current));
      const words = norm(heard);
      const fresh = words.filter((w) => !own.has(w));
      // the mic also hears the speaker: only react to words the AI isn't saying itself
      if (fresh.length >= 3 || (fresh.length >= 2 && fresh.length / words.length > 0.6)) {
        // the user is talking (not just the speaker's echo): stop reading and listen to them
        stopBarge();
        gen.current++; // the answer being read is dropped
        stopSpeech();
        speakingText.current = "";
        listenRef.current(heard.trim());
      }
    };
    r.onerror = () => {};
    r.onend = () => {
      if (barge.current === r) barge.current = null;
    };
    barge.current = r;
    try {
      r.start();
    } catch {
      barge.current = null;
    }
  }, []);

  startBargeRef.current = startBarge;

  const listen = useCallback((prefix = "") => {
    const C = recognitionClass();
    if (!C) return setState("unsupported");
    stopBarge();
    const r = new C();
    r.lang = "sv-SE";
    r.interimResults = true;
    r.continuous = false;
    let final = prefix ? prefix + " " : "";
    let blocked = false;
    let now = "";
    let lastText = "";
    let lastChange = Date.now();
    const watch = setInterval(() => {
      if (!now) return;
      if (now !== lastText) {
        lastText = now;
        lastChange = Date.now();
      } else if (Date.now() - lastChange > 650) {
        clearInterval(watch);
        try {
          r.stop(); // the user paused: send now instead of waiting for the browser's long silence timeout
        } catch {}
      }
    }, 120);
    r.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) final += t;
        else interim += t;
      }
      now = (final + interim).trim();
      setHeard(now);
    };
    r.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        blocked = true;
        setErr("Mikrofonen är blockerad. Tillåt mikrofon för sidan i webbläsarens inställningar.");
      } else if (e.error !== "no-speech" && e.error !== "aborted") {
        setErr(`Taligenkänning: ${e.error}`);
      }
    };
    r.onend = () => {
      clearInterval(watch);
      rec.current = null;
      if (!final.trim() && now) final = now; // stopped early: use what was heard so far
      if (!active.current) return;
      const text = final.trim();
      if (blocked) return setState("paused");
      if (!text) {
        misses.current += 1;
        if (misses.current >= 3) return setState("paused"); // silence: stop draining the battery
        return listenRef.current();
      }
      misses.current = 0;
      setErr(null);
      turn(text);
    };
    rec.current = r;
    setHeard(prefix);
    if (prefix) now = prefix;
    setState("listening");
    try {
      r.start();
    } catch {
      setState("paused");
    }
  }, [turn]);
  listenRef.current = listen;

  // ---- ChatGPT realtime voice (when OPENAI_API_KEY is on the server and it is switched on) -------------------
  const rt = useRef<RealtimeCall | null>(null);
  const [rtMode, setRtMode] = useState(false);
  const [muted, setMuted] = useState(false);
  const rtReady = useRef(false);
  useEffect(() => {
    realtimeInfo().then((i) => (rtReady.current = !!i?.available && !!i.settings.enabled));
  }, []);
  const [rtConv, setRtConv] = useState<string | null>(null);
  const rtConvRef = useRef<string | null>(null);
  const rtLog = useRef<Promise<unknown>>(Promise.resolve());
  const startRealtime = useCallback(() => {
    rt.current?.stop();
    rtConvRef.current = null;
    setRtConv(null);
    setOpen(true);
    setErr(null);
    setHeard("");
    setReply("");
    setLag(null);
    setMuted(false);
    setRtMode(true);
    active.current = true;
    const call = new RealtimeCall({
      onState: (st) => active.current && setState(st === "connecting" ? "thinking" : st),
      onUser: (t) => setHeard(t),
      onAssistant: (t) => setReply(t),
      onTool: (name, args) => setDoing(name ? toolLabel(name, args ?? {}) : null),
      onLatency: (sec) => setLag({ ai: sec, total: sec }),
      onError: (m) => setErr(m),
      onTurn: (role, text) => {
        // keep the call as a conversation under AI (in order: one request at a time)
        rtLog.current = rtLog.current.then(() =>
          fetch("/api/bridge/ai/realtime/log", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ conversation_id: rtConvRef.current, role, text }),
          })
            .then((r) => (r.ok ? r.json() : null))
            .then((d: { conversation_id?: string } | null) => {
              if (d?.conversation_id) {
                rtConvRef.current = d.conversation_id;
                setRtConv(d.conversation_id);
                // the AI tab (if open) shows the call as it happens
                window.dispatchEvent(new CustomEvent("ai-conversation-updated", { detail: { id: d.conversation_id } }));
              }
            })
            .catch(() => {}),
        );
      },
    });
    rt.current = call;
    call.start().catch((e) => {
      setErr((e as Error).message);
      setState("paused");
      call.stop();
      if (rt.current === call) rt.current = null;
    });
  }, []);

  const startCall = useCallback(() => {
    if (rtReady.current && !provider.current) return startRealtime(); // the chat's "Prata" keeps its own AI
    setRtMode(false);
    // start the AI's process now, while the user is still talking (the first answer comes much faster)
    fetch("/api/bridge/ai/warm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversation_id: convRef.current, provider: provider.current }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((d: { conversation_id?: string } | null) => d?.conversation_id && remember(d.conversation_id))
      .catch(() => {});
    setOpen(true);
    setErr(null);
    active.current = true;
    misses.current = 0;
    if (!supported()) return setState("unsupported");
    listen();
  }, [listen, startRealtime]);

  const stop = useCallback(() => {
    active.current = false;
    rt.current?.stop();
    rt.current = null;
    stopBarge();
    rec.current?.abort();
    stopSpeech();
    setState("idle");
  }, []);

  useEffect(() => {
    const on = (e: Event) => {
      const d = (e as CustomEvent<{ conversationId?: string; provider?: AIProviderId }>).detail ?? {};
      if (d.conversationId) remember(d.conversationId);
      provider.current = d.provider;
      startCall();
    };
    window.addEventListener("voice-open", on);
    return () => window.removeEventListener("voice-open", on);
  }, [startCall]);
  useEffect(() => () => stop(), [stop]);

  const main = () => {
    if (rtMode) {
      // realtime: it hears by itself; a tap interrupts the answer, or mutes / unmutes the mic
      if (!rt.current) return startRealtime();
      if (state === "speaking") return rt.current.interrupt();
      if (muted) toggleMute();
      return;
    }
    if (state === "listening") rec.current?.stop(); // done talking: send what was heard
    else if (state === "speaking") stopSpeech(); // interrupt -> listens again
    else if (state === "paused" || state === "idle") {
      primeSpeech();
      active.current = true;
      misses.current = 0;
      listen();
    }
  };
  const close = () => {
    playCallEnd();
    stop();
    setMuted(false);
    setOpen(false);
  };
  // mute: realtime keeps the call but sends no sound; the classic voice stops listening until you unmute
  const toggleMute = () => {
    const m = !muted;
    setMuted(m);
    if (rtMode) return rt.current?.setMuted(m);
    if (m) {
      active.current = false;
      rec.current?.abort();
      stopBarge();
      setState("paused");
    } else {
      active.current = true;
      misses.current = 0;
      listen();
    }
  };
  const fresh = () => {
    remember(null);
    setHeard("");
    setReply("");
  };

  if (!open) {
    return (
      <button className="vw-fab" onClick={() => { primeSpeech(); playCallStart(); startCall(); }} aria-label="Prata med AI" title="Prata med AI">
        <VoiceOrb state="idle" size={54} />
      </button>
    );
  }

  const hint = rtMode
    ? muted ? "Mikrofonen är av" : state === "speaking" ? "Prata eller tryck för att avbryta" : state === "listening" ? "Prata fritt" : ""
    : state === "listening" ? "Tryck när du pratat klart" : state === "speaking" ? (canBarge() ? "Prata eller tryck för att avbryta" : "Tryck för att avbryta") : state === "paused" || state === "idle" ? "Tryck för att prata" : "";
  return (
    <div className={`vw-card ${state}`} role="dialog" aria-label="Röstsamtal med AI">
      <div className="vw-head">
        <span className="vw-title">{rtMode && muted ? "Mikrofon av" : STATUS[state]}{rtMode && <span className="vw-rt">Realtid</span>}</span>
        <span className="spacer" />
        <button className="icon-btn" onClick={fresh} title="Nytt samtal" aria-label="Nytt samtal"><IconPlus size={14} /></button>
        <button className="icon-btn" onClick={close} title="Stäng" aria-label="Stäng"><IconX /></button>
      </div>
      <button className={`vw-orb ${state}`} onClick={main} disabled={state === "thinking" || state === "unsupported"} aria-label={hint || STATUS[state]}>
        <VoiceOrb state={muted ? "paused" : state} size={168} level={rtMode ? () => rt.current?.level() ?? 0 : speechLevel} />
      </button>
      {hint && <div className="vw-hint">{hint}</div>}
      {doing && <div className="vw-doing"><span className="dot wait" /> {doing}</div>}
      {err && <div className="notice notice-err">{err}</div>}
      {heard && <p className="vw-heard">”{heard}”</p>}
      {reply ? <Lyrics text={reply} speaking={state === "speaking"} level={rtMode ? () => rt.current?.level() ?? 0 : speechLevel} /> : <div className="ly ly-empty" />}
      <div className="vw-foot">
        <button className={`vw-ctl ${muted ? "on" : ""}`} onClick={toggleMute} aria-pressed={muted} aria-label={muted ? "Slå på mikrofonen" : "Stäng av mikrofonen"} title={muted ? "Slå på mikrofonen" : "Stäng av mikrofonen"}>
          {muted ? (
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M3 3l18 18M9 9v3a3 3 0 0 0 5.1 2.1M15 9.3V5a3 3 0 0 0-5.7-1.3M19 11a7 7 0 0 1-1.2 3.9M5 11a7 7 0 0 0 11.3 5.5M12 18v3" /></svg>
          ) : <IconMic size={18} />}
        </button>
        {(rtMode ? rtConv : conv) && (
          <Link href="/ai" className="vw-ctl vw-open" title="Öppna samtalet under AI" onClick={() => {
            const id = rtMode ? rtConv : conv;
            try { localStorage.setItem("ai-open", id!); } catch {}
            window.dispatchEvent(new CustomEvent("ai-open", { detail: { id } }));
          }}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /></svg>
            <span>Visa i AI</span>
          </Link>
        )}
        <span className="spacer" />
        <button className="vw-hang" onClick={close} aria-label="Lägg på" title="Lägg på"><IconPhoneOff size={18} /></button>
      </div>
      <div className="vw-note small muted">Order läses upp och kräver ditt ”ja”. Reglerna gäller.</div>
    </div>
  );
}
