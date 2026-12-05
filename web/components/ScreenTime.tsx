"use client";
import { useEffect, useState } from "react";
import { bridge } from "@/lib/api";

type Day = { day: string } & Partial<Record<Section, number>>;
type Section = "trading" | "journal" | "ai" | "agents" | "settings";
type Data = { today: string; sections: Section[]; days: Day[] };

const LABEL: Record<Section, string> = { trading: "Trading", journal: "Journal", ai: "AI", agents: "Agenter", settings: "Inställningar" };
const ORDER: Section[] = ["trading", "agents", "ai", "journal", "settings"];
const total = (d?: Day) => (d ? ORDER.reduce((a, s) => a + (d[s] ?? 0), 0) : 0);
export const hm = (sec: number) => {
  const m = Math.round(sec / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
};
const dayLabel = (d: string) => new Date(`${d}T12:00:00`).toLocaleDateString("sv-SE", { weekday: "short", day: "numeric" });

// Inställningar → Förbrukning → Skärmtid: how long the app was in use today and per tab, and the last 14 days.
export function ScreenTime() {
  const [data, setData] = useState<Data | null>(null);
  useEffect(() => {
    const load = () => bridge<Data>("screen-time?days=14").then(setData).catch(() => {});
    load();
    const iv = setInterval(load, 60_000);
    return () => clearInterval(iv);
  }, []);
  if (!data) return <div className="small muted">Laddar…</div>;
  const today = data.days.find((d) => d.day === data.today);
  const t = total(today);
  // the last 14 days, empty days included
  const days: Day[] = Array.from({ length: 14 }, (_, i) => {
    const d = new Date(`${data.today}T12:00:00`);
    d.setDate(d.getDate() - (13 - i));
    const key = d.toLocaleDateString("sv-SE");
    return data.days.find((x) => x.day === key) ?? { day: key };
  });
  const max = Math.max(3600, ...days.map(total));
  const week = days.slice(-7).reduce((a, d) => a + total(d), 0);
  return (
    <div className="st">
      <div className="st-top">
        <div>
          <div className="small muted">Idag</div>
          <div className="st-big num">{hm(t)}</div>
        </div>
        <div>
          <div className="small muted">Senaste 7 dagarna</div>
          <div className="st-mid num">{hm(week)} <span className="small muted">· snitt {hm(week / 7)}/dag</span></div>
        </div>
      </div>
      <div className="st-rows">
        {ORDER.map((s) => {
          const v = today?.[s] ?? 0;
          return (
            <div key={s} className="st-row">
              <span className="st-dot" data-s={s} />
              <span className="st-name">{LABEL[s]}</span>
              <span className="st-bar"><span data-s={s} style={{ width: `${t ? (v / t) * 100 : 0}%` }} /></span>
              <span className="st-val num">{hm(v)}</span>
            </div>
          );
        })}
      </div>
      <div className="st-days" role="img" aria-label="Skärmtid per dag, senaste 14 dagarna">
        {days.map((d) => (
          <div key={d.day} className={`st-day ${d.day === data.today ? "today" : ""}`} title={`${dayLabel(d.day)}: ${hm(total(d))}\n${ORDER.filter((s) => d[s]).map((s) => `${LABEL[s]} ${hm(d[s]!)}`).join("\n")}`}>
            <div className="st-col">
              {ORDER.map((s) => (d[s] ? <span key={s} data-s={s} style={{ height: `${(d[s]! / max) * 100}%` }} /> : null))}
            </div>
            <span className="st-lbl">{dayLabel(d.day).replace(".", "")}</span>
          </div>
        ))}
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        Räknas när appen är öppen och du har gjort något de senaste 15 minuterna (att titta på ett diagram räknas). Alla enheter läggs ihop, en dag går från midnatt till midnatt.
      </p>
    </div>
  );
}
