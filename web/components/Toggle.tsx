"use client";
import { IconLock } from "./Icons";

export function Toggle({ on, onChange, locked, label }: { on: boolean; onChange?: (v: boolean) => void; locked?: boolean; label: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      className={`switch ${on ? "on" : ""} ${locked ? "locked" : ""}`}
      onClick={() => !locked && onChange?.(!on)}
      title={locked ? "Krävs av dina regler" : undefined}
    >
      <span className="switch-knob">{locked && <IconLock size={9} />}</span>
    </button>
  );
}
