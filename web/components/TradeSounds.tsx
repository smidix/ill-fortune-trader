"use client";
import { useEffect, useRef } from "react";
import { bridge } from "@/lib/api";
import { playSound, unlockAudio } from "@/lib/sounds";
import { useSnap } from "./LiveProvider";

type Deal = { position_id: number; entry: string; comment?: string | null; time: number };
const REASON = /^\s*\[?\s*(sl|tp|so)\b/i;

// Plays trade sounds from changes between snapshots of the account on screen: a position that appears (filled),
// shrinks (partial take profit) or disappears (SL / TP / closed - the closing deal's comment says which), new pending
// orders, the day's goal and the day lock. Switching account starts over silently.
export function TradeSounds() {
  const { snap } = useSnap();
  const prev = useRef<{ login: number; pos: Map<number, number>; orders: Set<number>; locked: boolean; goal: boolean } | null>(null);

  useEffect(() => {
    const once = () => unlockAudio();
    window.addEventListener("pointerdown", once, { once: true });
    return () => window.removeEventListener("pointerdown", once);
  }, []);

  useEffect(() => {
    if (!snap) return;
    const now = {
      login: snap.account.login,
      pos: new Map(snap.positions.map((p) => [p.ticket, p.volume] as [number, number])),
      orders: new Set((snap.orders ?? []).map((o) => o.ticket)),
      locked: !!snap.status.locked,
      goal: !!snap.status.target_reached,
    };
    const was = prev.current;
    prev.current = now;
    if (!was || was.login !== now.login) return;

    const opened = [...now.pos.keys()].filter((t) => !was.pos.has(t));
    const gone = [...was.pos.keys()].filter((t) => !now.pos.has(t));
    const shrunk = [...now.pos.entries()].some(([t, v]) => (was.pos.get(t) ?? v) > v + 1e-9);
    const placed = [...now.orders].some((t) => !was.orders.has(t));

    if (gone.length) {
      bridge<Deal[]>("deals?days=1")
        .then((ds) => {
          const why = gone.map((t) => {
            const out = ds.filter((d) => d.position_id === t && d.entry !== "in").sort((a, b) => b.time - a.time)[0];
            return (out?.comment?.match(REASON)?.[1] ?? "").toLowerCase();
          });
          playSound(why.includes("tp") ? "tp" : why.some((w) => w === "sl" || w === "so") ? "sl" : "closed");
        })
        .catch(() => playSound("closed"));
    } else if (opened.length) {
      playSound("fill");
    } else if (shrunk) {
      playSound("partial");
    } else if (placed) {
      playSound("placed");
    }
    if (now.goal && !was.goal) setTimeout(() => playSound("goal"), 500);
    if (now.locked && !was.locked) setTimeout(() => playSound("locked"), 900);
  }, [snap]);

  return null;
}
