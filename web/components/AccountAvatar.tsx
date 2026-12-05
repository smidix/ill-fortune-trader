"use client";
import { useEffect, useState } from "react";

// Per-account avatar (emoji or initial on a colour), saved on the server so it follows between devices.
// Real accounts always get a red ring so they can never be mistaken for a demo account.

export type AcctIcon = { icon: string; color: string };
export const ICONS = ["🦅", "🐂", "🐻", "🦊", "🐺", "💎", "🚀", "⚡", "🔥", "🎯", "🧪", "💰", "🌙", "⭐", "🛡️", "🧠"];
export const COLORS = ["#2c2c30", "#0a84ff", "#30d158", "#ff9f0a", "#ff453a", "#bf5af2", "#64d2ff", "#e5c07b"];

let cache: Record<string, AcctIcon> | null = null;
const subs = new Set<(v: Record<string, AcctIcon>) => void>();

async function load() {
  if (cache) return cache;
  try {
    const r = await fetch("/api/settings?key=account-icons");
    cache = ((await r.json()) as { value: Record<string, AcctIcon> | null }).value ?? {};
  } catch {
    cache = {};
  }
  subs.forEach((f) => f(cache!));
  return cache;
}

export async function setAccountIcon(login: number, v: AcctIcon | null) {
  const cur = { ...(await load()) };
  if (v) cur[login] = v;
  else delete cur[login];
  cache = cur;
  subs.forEach((f) => f(cur));
  await fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key: "account-icons", value: cur }) }).catch(() => {});
}

export function useAccountIcons() {
  const [v, setV] = useState<Record<string, AcctIcon>>(cache ?? {});
  useEffect(() => {
    subs.add(setV);
    load().then(setV);
    return () => {
      subs.delete(setV);
    };
  }, []);
  return v;
}

export function AccountAvatar({ login, label, real, size = 26 }: { login?: number; label?: string | null; real?: boolean; size?: number }) {
  const icons = useAccountIcons();
  const v = login ? icons[login] : undefined;
  const letter = (label || (real ? "R" : "D")).trim().charAt(0).toUpperCase();
  return (
    <span className={`acct-av ${real ? "real" : ""}`} style={{ width: size, height: size, fontSize: v?.icon ? size * 0.55 : size * 0.45, ["--av" as string]: v?.color ?? "#2c2c30" }}
      title={real ? "Riktigt konto" : "Demokonto"}>
      {v?.icon || letter}
    </span>
  );
}
