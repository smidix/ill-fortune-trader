"use client";
import { useState } from "react";
import { bridge } from "@/lib/api";
import { IconLock } from "./Icons";
import { useSnap } from "./LiveProvider";
import { useToast } from "./Toast";

// "Klar för idag": the owner locks their own manual trading until midnight. Can't be undone before the day rolls
// over (that is the point); closing positions still works and agents are not affected.
export function LockToday({ variant }: { variant: "icon" | "row" }) {
  const { snap, refresh } = useSnap();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const locked = !!snap?.status.locked;
  const lock = async () => {
    if (locked || busy) return;
    if (!window.confirm("Lås din egen handel resten av dagen?\n\nDu kan inte låsa upp förrän vid midnatt. Stänga positioner går fortfarande, och agenterna påverkas inte.")) return;
    setBusy(true);
    try {
      await bridge("rules/lock-today", { method: "POST" });
      await refresh();
      toast("Handeln är låst till midnatt");
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  const title = locked ? `Låst för idag – ${snap?.status.lock_reason ?? ""}` : "Lås min handel resten av dagen";
  if (variant === "icon") {
    return (
      <button className={`icon-btn ${locked ? "lock-on" : ""}`} onClick={lock} disabled={busy} title={title} aria-label={title} aria-pressed={locked}>
        <IconLock size={16} />
      </button>
    );
  }
  return (
    <div className="set-row">
      <div>
        <div className="set-label">Lås min handel för idag</div>
        <div className="small muted">
          {locked ? `Låst till midnatt: ${snap?.status.lock_reason ?? ""}.` : "Stoppar dina egna affärer (knapparna och AI-chatten) till midnatt. Går inte att ångra; stänga positioner fungerar, agenterna fortsätter."}
        </div>
      </div>
      <button className={`btn btn-sm ${locked ? "" : "btn-danger-ghost"}`} onClick={lock} disabled={locked || busy}>
        <IconLock size={14} /> {locked ? "Låst" : "Lås"}
      </button>
    </div>
  );
}
