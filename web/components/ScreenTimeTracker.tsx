"use client";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";

// Counts the time the app is in use, per tab, and sends it to the bridge every 30 s (Inställningar → Förbrukning →
// Skärmtid). A second counts when the page is visible and someone did something in the last IDLE_S seconds - long
// enough to watch a chart without touching it, short enough that a forgotten open window stops counting.
const IDLE_S = 15 * 60;
const SEND_S = 30;
// Presence: while the app is in front, focused and touched in the last ACTIVE_INPUT_S seconds, ping /presence every
// PRESENCE_S s (and right away on the first input after a pause) - the bridge holds pushes back meanwhile, so a trade
// placed on the computer doesn't buzz the phone. Stricter than screen time: a window left open stops it quickly.
const ACTIVE_INPUT_S = 3 * 60;
const PRESENCE_S = 20;
export const SECTION_OF: Record<string, string> = { "/": "trading", "/journal": "journal", "/ai": "ai", "/agents": "agents", "/settings": "settings" };

export function ScreenTimeTracker() {
  const path = usePathname();
  const section = SECTION_OF[path] ?? null;
  const sec = useRef<string | null>(section);
  const pending = useRef<Record<string, number>>({});
  const lastInput = useRef(Date.now());
  const lastPing = useRef(0);
  const ping = () => {
    if (document.visibilityState !== "visible" || !document.hasFocus()) return;
    if (Date.now() - lastInput.current > ACTIVE_INPUT_S * 1000 || Date.now() - lastPing.current < PRESENCE_S * 1000) return;
    lastPing.current = Date.now();
    fetch("/api/bridge/presence", { method: "POST", keepalive: true }).catch(() => {});
  };

  const flush = () => {
    const p = pending.current;
    pending.current = {};
    for (const [s, n] of Object.entries(p)) {
      if (n < 1) continue;
      fetch("/api/bridge/screen-time", {
        method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ section: s, seconds: Math.min(120, Math.round(n)) }),
      }).catch(() => {});
    }
  };

  useEffect(() => {
    if (sec.current !== section) flush(); // the time so far belongs to the tab that was open
    sec.current = section;
  }, [section]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const touch = () => { lastInput.current = Date.now(); ping(); };
    const evs = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "scroll"] as const;
    evs.forEach((e) => window.addEventListener(e, touch, { passive: true, capture: true }));
    let since = 0;
    const iv = setInterval(() => {
      const s = sec.current;
      if (s && document.visibilityState === "visible" && Date.now() - lastInput.current < IDLE_S * 1000) {
        pending.current[s] = (pending.current[s] ?? 0) + 1;
      }
      if (++since >= SEND_S) { since = 0; flush(); }
      ping();
    }, 1000);
    const onHide = () => { if (document.visibilityState === "hidden") flush(); else lastInput.current = Date.now(); };
    document.addEventListener("visibilitychange", onHide);
    window.addEventListener("pagehide", flush);
    return () => {
      clearInterval(iv);
      evs.forEach((e) => window.removeEventListener(e, touch, { capture: true }));
      document.removeEventListener("visibilitychange", onHide);
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}
