"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

// The AI's answer shown like song lyrics: a fixed-height area that fades out at the top and bottom, the part being
// spoken right now lit up and kept in the middle, scrolling on by itself - so the card never changes size.
//
// Syncing to the voice: the position only moves while the voice is actually audible (`level`, the live loudness of
// what is played), at the voice's speaking rate. The rate is learned: after each answer that was heard to the end,
// characters / audible seconds updates it (kept per device), so pauses and faster or slower voices stay in step.

const RATE_KEY = "lyrics-rate";
const DEFAULT_RATE = 14; // characters per audible second
let rate = (() => {
  try {
    const r = Number(localStorage.getItem(RATE_KEY));
    return r >= 6 && r <= 30 ? r : DEFAULT_RATE;
  } catch {
    return DEFAULT_RATE;
  }
})();
function learn(chars: number, seconds: number) {
  if (seconds < 1.5 || chars < 20) return;
  const r = Math.min(30, Math.max(6, chars / seconds));
  rate = rate * 0.6 + r * 0.4;
  try {
    localStorage.setItem(RATE_KEY, rate.toFixed(2));
  } catch {}
}

const AUDIBLE = 0.02;

export function Lyrics({ text, speaking, level }: { text: string; speaking: boolean; level?: () => number }) {
  const box = useRef<HTMLDivElement>(null);
  const [spoken, setSpoken] = useState(0);
  const pos = useRef(0); // characters spoken (estimate)
  const voiced = useRef(0); // audible seconds of this answer
  const textRef = useRef(text);
  textRef.current = text;
  const levelRef = useRef(level);
  levelRef.current = level;

  // a new answer starts from the top
  const first = text.slice(0, 24);
  useEffect(() => {
    pos.current = 0;
    voiced.current = 0;
    setSpoken(0);
  }, [first]);

  useEffect(() => {
    if (!speaking) {
      // the voice stopped: learn its rate if the answer was heard (about) to the end, then light everything
      if (voiced.current > 0 && pos.current >= textRef.current.length * 0.7) learn(textRef.current.length, voiced.current);
      voiced.current = 0;
      pos.current = textRef.current.length;
      setSpoken(textRef.current.length);
      return;
    }
    let last = performance.now();
    const t = setInterval(() => {
      const now = performance.now();
      const dt = (now - last) / 1000;
      last = now;
      const audible = levelRef.current ? levelRef.current() > AUDIBLE : true;
      if (!audible) return;
      voiced.current += dt;
      pos.current = Math.min(textRef.current.length, pos.current + dt * rate);
      setSpoken(pos.current);
    }, 50);
    return () => clearInterval(t);
  }, [speaking]);

  // keep the current word in the middle
  useLayoutEffect(() => {
    const el = box.current;
    const cur = el?.querySelector<HTMLElement>(".ly-now");
    if (!el || !cur) return;
    const target = cur.offsetTop - el.clientHeight / 2 + cur.offsetHeight / 2;
    if (Math.abs(el.scrollTop - target) > 4) el.scrollTo({ top: Math.max(0, target), behavior: "smooth" });
  }, [spoken, text]);

  const words = text.split(/(\s+)/);
  let p = 0;
  let marked = false;
  return (
    <div className="ly" ref={box} aria-live="polite">
      <p className="ly-text">
        {words.map((w, i) => {
          const from = p;
          p += w.length;
          if (/^\s+$/.test(w)) return w;
          const done = from < spoken;
          const now = !marked && p >= spoken;
          if (now) marked = true;
          return (
            <span key={i} className={now ? "ly-now" : done ? "ly-done" : "ly-next"}>
              {w}
            </span>
          );
        })}
      </p>
    </div>
  );
}
