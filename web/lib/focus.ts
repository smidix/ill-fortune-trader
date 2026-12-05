"use client";
import { useSyncExternalStore } from "react";

// The position picked in Positioner & ordrar: charts of its symbol then show only that position's lines, so
// stacked positions at the same price can be told apart and dragged one at a time. null = show all.
let focused: number | null = null;
const subs = new Set<() => void>();

export function setFocusedPosition(ticket: number | null) {
  if (ticket === focused) return;
  focused = ticket;
  subs.forEach((f) => f());
}

export function useFocusedPosition(): number | null {
  return useSyncExternalStore(
    (f) => { subs.add(f); return () => { subs.delete(f); }; },
    () => focused,
    () => null,
  );
}
