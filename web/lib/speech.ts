// Reading answers aloud: natural server voices (bridge /tts, see bridge/app/tts.py) with the browser's own voice
// as a fallback. One shared <audio> element, unlocked in the user's tap (iOS), and an analyser that gives the
// voice orb a live level to dance to.

let audio: HTMLAudioElement | null = null;
let ctx: AudioContext | null = null;
let analyser: AnalyserNode | null = null;
let buf: Uint8Array<ArrayBuffer> | null = null;
let engine: string | null = null;
let stopped = false;
let synthLevel = 0; // fallback "level" while the browser voice speaks (no audio graph for it)

let endCurrent: (() => void) | null = null; // resolves the sentence playing now (used when interrupted)

/** A tiny valid silent WAV, played inside the user's tap to unlock audio on iOS. */
function silentWav(): string {
  const n = 800; // 0.1 s at 8 kHz, 8-bit mono
  const b = new Uint8Array(44 + n);
  const dv = new DataView(b.buffer);
  const str = (o: number, t: string) => [...t].forEach((c, i) => (b[o + i] = c.charCodeAt(0)));
  str(0, "RIFF"); dv.setUint32(4, 36 + n, true); str(8, "WAVEfmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true);
  dv.setUint16(22, 1, true); dv.setUint32(24, 8000, true); dv.setUint32(28, 8000, true); dv.setUint16(32, 1, true);
  dv.setUint16(34, 8, true); str(36, "data"); dv.setUint32(40, n, true); b.fill(128, 44);
  let bin = "";
  b.forEach((x) => (bin += String.fromCharCode(x)));
  return `data:audio/wav;base64,${btoa(bin)}`;
}

/** Call inside the tap that starts a call: unlocks audio playback and speech synthesis on iOS. */
export function primeAudio() {
  stopped = false;
  try {
    if (!audio) {
      audio = new Audio();
      audio.preload = "auto";
      (audio as HTMLAudioElement & { playsInline?: boolean }).playsInline = true;
    }
    audio.src = silentWav();
    audio.play().catch(() => {});
    const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (AC && !ctx) {
      ctx = new AC();
      analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      buf = new Uint8Array(analyser.frequencyBinCount);
      ctx.createMediaElementSource(audio).connect(analyser);
      analyser.connect(ctx.destination);
    }
    ctx?.resume().catch(() => {});
  } catch {}
  try {
    const u = new SpeechSynthesisUtterance(" ");
    u.volume = 0;
    window.speechSynthesis?.speak(u);
  } catch {}
}

/** 0..1 loudness of whatever is being read aloud right now. */
export function speechLevel(): number {
  if (analyser && buf && audio && !audio.paused) {
    analyser.getByteTimeDomainData(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = (buf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.min(1, Math.sqrt(sum / buf.length) * 4);
  }
  return synthLevel;
}

let wakeSpeaker: (() => void) | null = null;

export function stopSpeech() {
  stopped = true;
  wakeSpeaker?.();
  try {
    audio?.pause();
  } catch {}
  endCurrent?.();
  endCurrent = null;
  window.speechSynthesis?.cancel();
  synthLevel = 0;
}

async function serverEngine(): Promise<string> {
  if (engine) return engine;
  try {
    const r = await fetch("/api/bridge/tts/options");
    engine = ((await r.json()) as { settings: { engine: string } }).settings.engine;
  } catch {
    engine = "browser";
  }
  return engine;
}
export function resetVoiceEngine() {
  engine = null;
}

// After a failure the device's voice is used straight away (no waiting on every answer) until the server voice
// is tested OK again in Inställningar, or for SERVER_RETRY_MS. Remembered across reloads.
const FAILED_KEY = "tts-failed-at";
const SERVER_RETRY_MS = 30 * 60_000;
let serverFailedAt = (() => {
  try {
    return Number(localStorage.getItem(FAILED_KEY)) || 0;
  } catch {
    return 0;
  }
})();
function markServer(ok: boolean) {
  serverFailedAt = ok ? 0 : Date.now();
  try {
    if (ok) localStorage.removeItem(FAILED_KEY);
    else localStorage.setItem(FAILED_KEY, String(serverFailedAt));
  } catch {}
}
export const serverVoiceFailing = () => Date.now() - serverFailedAt < SERVER_RETRY_MS;
export let lastVoiceError: string | null = null;

const DEVICE_VOICE_KEY = "device-voice";
/** Swedish voices this device offers, best first (Premium/Enhanced/Neural ones sound far more natural). */
export function deviceVoices(): SpeechSynthesisVoice[] {
  const vs = typeof window === "undefined" ? [] : window.speechSynthesis?.getVoices() ?? [];
  const rank = (v: SpeechSynthesisVoice) =>
    /premium|natural|neural/i.test(v.name) ? 0 : /enhanced|förbättrad/i.test(v.name) ? 1 : /google/i.test(v.name) ? 3 : v.localService ? 2 : 4;
  return vs.filter((v) => v.lang.toLowerCase().replace("_", "-").startsWith("sv")).sort((a, b) => rank(a) - rank(b));
}
export const isNaturalVoice = (v: SpeechSynthesisVoice) => /premium|enhanced|förbättrad|natural|neural/i.test(v.name);
export function chosenDeviceVoice(): string {
  try {
    return localStorage.getItem(DEVICE_VOICE_KEY) ?? "";
  } catch {
    return "";
  }
}
export function chooseDeviceVoice(uri: string) {
  try {
    if (uri) localStorage.setItem(DEVICE_VOICE_KEY, uri);
    else localStorage.removeItem(DEVICE_VOICE_KEY);
  } catch {}
}

/** The voice to read with on this device: the one picked in Inställningar, else the most natural Swedish one. */
export function bestBrowserVoice(): SpeechSynthesisVoice | null {
  const sv = deviceVoices();
  const pick = chosenDeviceVoice();
  return (
    (pick ? sv.find((v) => v.voiceURI === pick) : undefined) ??
    sv.find((v) => /natural|neural|premium|enhanced|förbättrad/i.test(v.name)) ??
    sv.find((v) => /google/i.test(v.name)) ??
    sv.find((v) => /alva|klara/i.test(v.name)) ??
    sv[0] ??
    null
  );
}

async function fetchAudio(text: string, test = false): Promise<string> {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), test ? 8000 : 4000); // never keep the user waiting for a slow voice service
  try {
    const r = await fetch("/api/bridge/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, test }), signal: ctl.signal });
    if (!r.ok) {
      const b = await r.json().catch(() => ({}));
      throw new Error(b.message ?? b.detail ?? `Röst-tjänsten svarade ${r.status}`);
    }
    return URL.createObjectURL(await r.blob());
  } catch (e) {
    markServer(false);
    lastVoiceError = (e as Error).name === "AbortError" ? `Serverrösten svarade inte inom ${test ? 8 : 4} s.` : (e as Error).message;
    throw e;
  } finally {
    clearTimeout(t);
  }
}

/** For the settings page: how long the server voice takes, or why it fails. */
export function sayWithDevice(text: string) {
  stopped = false;
  return browserSay(text, null);
}

export async function testServerVoice(text: string): Promise<{ ok: boolean; ms: number; error?: string; engine: string }> {
  engine = null;
  const eng = await serverEngine();
  if (eng === "browser") return { ok: true, ms: 0, engine: eng };
  const t0 = performance.now();
  try {
    const url = await fetchAudio(text, true);
    const ms = Math.round(performance.now() - t0);
    markServer(true);
    await playUrl(url).catch(() => {});
    URL.revokeObjectURL(url);
    return { ok: true, ms, engine: eng };
  } catch {
    return { ok: false, ms: Math.round(performance.now() - t0), error: lastVoiceError ?? "okänt fel", engine: eng };
  }
}

function playUrl(url: string) {
  return new Promise<void>((resolve, reject) => {
    if (!audio) return reject(new Error("no audio"));
    endCurrent = resolve;
    audio.onended = () => resolve();
    audio.onerror = () => reject(new Error("playback"));
    audio.src = url;
    audio.play().catch(reject);
  });
}

function browserSay(sentence: string, voice: SpeechSynthesisVoice | null) {
  return new Promise<void>((resolve) => {
    if (!window.speechSynthesis) return resolve();
    const u = new SpeechSynthesisUtterance(sentence);
    u.lang = "sv-SE";
    voice = bestBrowserVoice() ?? voice;
    if (voice) u.voice = voice;
    u.rate = 1.05;
    u.onboundary = () => (synthLevel = 0.45 + Math.random() * 0.4);
    u.onend = () => {
      synthLevel = 0;
      resolve();
    };
    u.onerror = () => resolve();
    synthLevel = 0.5;
    window.speechSynthesis.speak(u);
  });
}

/** Read sentences aloud in order. Server voice sentence by sentence (the next one is fetched while the
 *  current plays); on any failure the rest is read with the browser's voice. */
export async function speak(sentences: string[], browserVoice: SpeechSynthesisVoice | null): Promise<void> {
  stopped = false;
  const useServer = (await serverEngine()) !== "browser" && !serverVoiceFailing();
  let fallback = !useServer;
  const pending: (Promise<string> | null)[] = sentences.map(() => null);
  const get = (i: number) => (pending[i] ??= fetchAudio(sentences[i]));
  for (let i = 0; i < sentences.length && !stopped; i++) {
    if (!fallback) {
      try {
        const url = await get(i);
        if (i + 1 < sentences.length) get(i + 1).catch(() => {}); // prefetch
        if (stopped) break;
        await playUrl(url);
        URL.revokeObjectURL(url);
        continue;
      } catch {
        fallback = true; // server voice unavailable: carry on with the browser's
      }
    }
    await browserSay(sentences[i], browserVoice);
  }
}

/** A speaker you can feed sentences while the answer is still streaming in: reading starts with the first
 *  complete sentence. Server voice with the next sentence prefetched; on any failure the device's voice.
 *  The device's voice gets the text through its own speech queue (the next part is queued while the current one
 *  is read, sentences that arrived meanwhile are merged), so it reads without a pause between sentences. */
export function createSpeaker(browserVoice: SpeechSynthesisVoice | null, onStart?: () => void) {
  stopped = false;
  const queue: string[] = [];
  const audio: (Promise<string> | null)[] = [];
  let ended = false;
  let useServer: boolean | null = null;
  let started = false;
  const wake = () => {
    const w = wakeSpeaker;
    wakeSpeaker = null;
    w?.();
  };
  // waits for push/end/stop or a change in the device queue; never longer than `ms` (a missed event can't hang it)
  const wait = (ms = 400) => new Promise<void>((r) => {
    const t = setTimeout(() => { if (wakeSpeaker === go) wakeSpeaker = null; r(); }, ms);
    const go = () => { clearTimeout(t); r(); };
    wakeSpeaker = go;
  });
  const fetchAt = (i: number) => (audio[i] ??= fetchAudio(queue[i]));

  const synth = typeof window !== "undefined" ? window.speechSynthesis : undefined;
  const keep: SpeechSynthesisUtterance[] = []; // Chrome drops events of utterances that get garbage collected
  let ahead = 0; // queued in the device's speech queue but not started yet
  let live = 0; // queued and not finished
  const say = (text: string) => {
    if (!synth) return;
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "sv-SE";
    const v = bestBrowserVoice() ?? browserVoice; // the choice in Inställningar may have changed since the call began
    if (v) u.voice = v;
    u.rate = 1.05;
    let begun = false;
    let fin = false;
    const finish = () => {
      if (fin) return;
      fin = true;
      if (!begun) ahead = Math.max(0, ahead - 1);
      live = Math.max(0, live - 1);
      if (!live) synthLevel = 0;
      wake();
    };
    u.onstart = () => {
      begun = true;
      ahead = Math.max(0, ahead - 1);
      synthLevel = 0.5;
      wake(); // queue what has arrived meanwhile, so it follows without a gap
    };
    u.onboundary = () => (synthLevel = 0.45 + Math.random() * 0.4);
    u.onend = finish;
    u.onerror = finish;
    keep.push(u);
    ahead++;
    live++;
    synth.speak(u);
  };
  const deviceBusyAhead = () => ahead > 0 && !!synth && (synth.pending || synth.speaking);
  const deviceDone = () => live === 0 || !synth || (!synth.speaking && !synth.pending);

  const done = (async () => {
    useServer = (await serverEngine()) !== "browser" && !serverVoiceFailing();
    let fallback = !useServer;
    let i = 0;
    while (!stopped) {
      if (i >= queue.length) {
        if (ended) break;
        await wait();
        continue;
      }
      if (!started) {
        started = true;
        onStart?.();
      }
      if (!fallback) {
        try {
          const url = await fetchAt(i);
          if (i + 1 < queue.length) fetchAt(i + 1).catch(() => {});
          if (stopped) break;
          await playUrl(url);
          URL.revokeObjectURL(url);
          i++;
          continue;
        } catch {
          fallback = true;
        }
      }
      if (deviceBusyAhead()) {
        await wait(); // one part is already waiting in the queue: collect more text first
        continue;
      }
      let text = queue[i++];
      while (i < queue.length && text.length + queue[i].length < 300) text += " " + queue[i++];
      say(text);
    }
    while (!stopped && !deviceDone()) await wait(500);
    keep.length = 0;
  })();
  return {
    push(sentence: string) {
      if (!sentence.trim()) return;
      queue.push(sentence.trim());
      if (useServer && queue.length === 1) fetchAt(0).catch(() => {}); // start synthesising right away
      wake();
    },
    end() {
      ended = true;
      wake();
    },
    done,
  };
}
