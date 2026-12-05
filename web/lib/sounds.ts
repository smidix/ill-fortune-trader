// Short call sounds, synthesised with Web Audio (no files): a soft rising two-note chime when a voice call starts,
// a falling one when you hang up. Call from the tap itself (browsers only start audio inside a user gesture).

let ctx: AudioContext | null = null;

function tone(c: AudioContext, freq: number, at: number, dur: number, gain = 0.12, type: OscillatorType = "sine") {
  const o = c.createOscillator();
  const g = c.createGain();
  o.type = type;
  o.frequency.setValueAtTime(freq, at);
  g.gain.setValueAtTime(0.0001, at);
  g.gain.exponentialRampToValueAtTime(gain, at + 0.015);
  g.gain.exponentialRampToValueAtTime(0.0001, at + dur);
  o.connect(g).connect(c.destination);
  o.start(at);
  o.stop(at + dur + 0.02);
}

function audio(): AudioContext | null {
  const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AC) return null;
  ctx ??= new AC();
  ctx.resume().catch(() => {});
  return ctx;
}

/** notes: [frequency, start offset s, length s?, gain?, wave?] */
function play(notes: [number, number, number?, number?, OscillatorType?][]) {
  try {
    const c = audio();
    if (!c) return;
    const t = c.currentTime + 0.02;
    notes.forEach(([f, d, len = 0.22, gain = 0.12, type = "sine"]) => tone(c, f, t + d, len, gain, type));
  } catch {}
}

/** iOS/Safari only start audio inside a tap: call once from the first pointerdown so later trade sounds can play. */
export function unlockAudio() {
  try {
    audio();
  } catch {}
}

/** Calling: two rising notes. */
export const playCallStart = () => play([[660, 0], [990, 0.13]]);
/** Hung up: two falling notes. */
export const playCallEnd = () => play([[740, 0], [440, 0.14]]);


// ---- trade sounds (Inställningar → Allmänt → Ljudeffekter) ------------------------------------------------
const KEY = "trade-sounds";
export function soundsOn(): boolean {
  try {
    return localStorage.getItem(KEY) !== "off";
  } catch {
    return true;
  }
}
export function setSoundsOn(on: boolean) {
  try {
    localStorage.setItem(KEY, on ? "on" : "off");
  } catch {}
}
const C5 = 523.25, E5 = 659.25, G5 = 783.99, C6 = 1046.5, E6 = 1318.5, G4 = 392, D4 = 293.66, A4 = 440;
export const SOUNDS = {
  /** a position opened (market order or a pending order that filled): bright double ding */
  fill: () => play([[E6, 0, 0.16, 0.1, "triangle"], [C6 * 1.5, 0.09, 0.26, 0.09, "triangle"]]),
  /** take profit: rising arpeggio */
  tp: () => play([[C5, 0, 0.18, 0.11, "triangle"], [E5, 0.08, 0.18, 0.11, "triangle"], [G5, 0.16, 0.2, 0.11, "triangle"], [C6, 0.24, 0.4, 0.12, "triangle"]]),
  /** a partial take profit (TP1-3, ½): two soft rising notes */
  partial: () => play([[E5, 0, 0.16, 0.1, "triangle"], [G5, 0.1, 0.28, 0.1, "triangle"]]),
  /** stop loss / stop out: low falling pair */
  sl: () => play([[G4, 0, 0.22, 0.13], [D4, 0.16, 0.42, 0.13]]),
  /** closed by hand: one neutral note */
  closed: () => play([[A4 * 2, 0, 0.2, 0.09, "triangle"]]),
  /** a pending order placed: short tick */
  placed: () => play([[C6 * 2, 0, 0.06, 0.06]]),
  /** an order refused by the rules: two low buzzes */
  rejected: () => play([[180, 0, 0.12, 0.05, "square"], [180, 0.16, 0.12, 0.05, "square"]]),
  /** day's goal reached: a chord */
  goal: () => play([[C5, 0, 0.6, 0.07], [E5, 0, 0.6, 0.07], [G5, 0, 0.6, 0.07], [C6, 0.12, 0.7, 0.08]]),
  /** trading locked for the day: closing low notes */
  locked: () => play([[A4, 0, 0.25, 0.09], [E5 / 2, 0.18, 0.5, 0.09]]),
};
export type SoundName = keyof typeof SOUNDS;
export function playSound(name: SoundName, force = false) {
  if (force || soundsOn()) SOUNDS[name]();
}
