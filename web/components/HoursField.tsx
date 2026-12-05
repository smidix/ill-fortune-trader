"use client";
// When an agent may open new trades: "Dygnet runt" (every day, all hours) or a window from–to in clock time
// (quarter hours, Swedish time) on chosen weekdays. Hours are stored as numbers: 9.5 = 09:30.
import { Select } from "./Select";
import { Toggle } from "./Toggle";

const WEEKDAYS = ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"];
const ALL = [0, 1, 2, 3, 4, 5, 6];
const TIMES = Array.from({ length: 24 * 4 + 1 }, (_, i) => i / 4); // 0, 0.25 … 24
export const clockOf = (h: number) => `${String(Math.floor(h)).padStart(2, "0")}:${String(Math.round((h % 1) * 60)).padStart(2, "0")}`;

export type Hours = { from: number; to: number; days: number[] };
export const isAllDay = (h: Hours) => h.from === 0 && h.to === 24 && h.days.length === 7;

export function HoursField({ value, onChange }: { value: Hours; onChange: (h: Hours) => void }) {
  const all = isAllDay(value);
  return (
    <div className="hours-field">
      <div className="set-row">
        <div><div className="set-label">Dygnet runt</div><div className="small muted">Alla dagar, alla timmar (öppna positioner sköts alltid)</div></div>
        <Toggle on={all} label="Dygnet runt" onChange={(v) => onChange(v ? { from: 0, to: 24, days: ALL } : { from: 8, to: 22, days: [0, 1, 2, 3, 4] })} />
      </div>
      {!all && (
        <>
          <div className="hours-times">
            <Select className="input" value={String(value.from)} onChange={(e) => onChange({ ...value, from: Number(e.target.value) })} aria-label="Från">
              {TIMES.slice(0, -1).map((t) => <option key={t} value={String(t)}>{clockOf(t)}</option>)}
            </Select>
            <span className="muted">till</span>
            <Select className="input" value={String(value.to)} onChange={(e) => onChange({ ...value, to: Number(e.target.value) })} aria-label="Till">
              {TIMES.slice(1).map((t) => <option key={t} value={String(t)}>{t === 24 ? "24:00 (midnatt)" : clockOf(t)}</option>)}
            </Select>
            <span className="small muted">svensk tid{value.from > value.to ? " · över midnatt" : ""}</span>
          </div>
          <div className="chips">
            {WEEKDAYS.map((d, i) => (
              <button key={d} type="button" className="chip" aria-pressed={value.days.includes(i)}
                onClick={() => onChange({ ...value, days: value.days.includes(i) ? value.days.filter((x) => x !== i) : [...value.days, i].sort() })}>{d}</button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
