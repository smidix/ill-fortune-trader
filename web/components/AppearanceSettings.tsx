"use client";
import { useEffect, useState } from "react";
import { ACCENTS, CANDLES, type Appearance, loadLocal, saveAppearance, syncAppearance } from "@/lib/appearance";

export function AppearanceSettings() {
  const [a, setA] = useState<Appearance | null>(null);
  useEffect(() => {
    setA(loadLocal());
    syncAppearance().then(setA);
  }, []);
  if (!a) return null;
  const set = (patch: Partial<Appearance>) => {
    const next = { ...a, ...patch };
    setA(next);
    saveAppearance(next);
  };
  const preview = (p: (typeof CANDLES)[number]) =>
    p.value === "custom" ? [a.up, a.down] : p.colors ?? ["var(--up)", "var(--down)"];

  return (
    <>
      <div className="set-row">
        <div>
          <div className="set-label">Accentfärg</div>
          <div className="small muted">Knappar, val och markeringar.</div>
        </div>
        <div className="ap-swatches" role="radiogroup" aria-label="Accentfärg">
          {ACCENTS.map((x) => (
            <button key={x.value} role="radio" aria-checked={a.accent === x.value} title={x.label}
              className={`ap-swatch ${a.accent === x.value ? "on" : ""}`} style={{ ["--sw" as string]: x.swatch }}
              onClick={() => set({ accent: x.value })}>
              <span className="sr-only">{x.label}</span>
            </button>
          ))}
        </div>
      </div>
      <div className="set-row ap-candles-row">
        <div>
          <div className="set-label">Candles</div>
          <div className="small muted">Färg på upp- och nedstaplar i charterna.</div>
        </div>
      </div>
      <div className="ap-candles" role="radiogroup" aria-label="Candle-färger">
        {CANDLES.map((p) => {
          const [up, down] = preview(p);
          return (
            <button key={p.value} role="radio" aria-checked={a.candles === p.value} className={`ap-candle ${a.candles === p.value ? "on" : ""}`}
              onClick={() => set({ candles: p.value })}>
              <svg viewBox="0 0 44 30" aria-hidden>
                <line x1="9" y1="4" x2="9" y2="26" stroke={down} strokeWidth="1.5" /><rect x="5" y="8" width="8" height="13" rx="1.5" fill={down} />
                <line x1="22" y1="2" x2="22" y2="22" stroke={up} strokeWidth="1.5" /><rect x="18" y="6" width="8" height="11" rx="1.5" fill={up} />
                <line x1="35" y1="1" x2="35" y2="18" stroke={up} strokeWidth="1.5" /><rect x="31" y="3" width="8" height="10" rx="1.5" fill={up} />
              </svg>
              <span>{p.label}</span>
            </button>
          );
        })}
      </div>
      {a.candles === "custom" && (
        <div className="ap-custom">
          <label>Upp <input type="color" value={a.up} onChange={(e) => set({ up: e.target.value })} /></label>
          <label>Ned <input type="color" value={a.down} onChange={(e) => set({ down: e.target.value })} /></label>
        </div>
      )}
    </>
  );
}
