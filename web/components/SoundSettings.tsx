"use client";
import { useEffect, useState } from "react";
import { playSound, setSoundsOn, soundsOn, type SoundName } from "@/lib/sounds";
import { Toggle } from "./Toggle";

const LIST: [SoundName, string][] = [
  ["fill", "Order fylld"], ["tp", "Take profit"], ["partial", "Delvis vinst (TP1–3, ½)"], ["sl", "Stop loss"],
  ["closed", "Stängd för hand"], ["placed", "Väntande order lagd"], ["rejected", "Order nekad"], ["goal", "Dagsmål nått"],
  ["locked", "Handeln låst"],
];

// Trade sounds on this device (saved in the browser): on/off and a button to hear each one.
export function SoundSettings() {
  const [on, setOn] = useState(true);
  useEffect(() => setOn(soundsOn()), []);
  return (
    <>
      <div className="set-row">
        <div>
          <div className="set-label">Ljudeffekter</div>
          <div className="small muted">Spelas när appen är öppen: fylld order, TP, SL och mer. Gäller den här enheten.</div>
        </div>
        <Toggle on={on} label="Ljudeffekter" onChange={(v) => { setOn(v); setSoundsOn(v); }} />
      </div>
      {on && (
        <div className="sound-list">
          {LIST.map(([k, label]) => (
            <button key={k} type="button" className="chip" onClick={() => playSound(k, true)} title="Spela upp">▶ {label}</button>
          ))}
        </div>
      )}
    </>
  );
}
