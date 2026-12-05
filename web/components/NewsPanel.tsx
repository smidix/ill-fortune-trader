"use client";
import { useEffect, useState } from "react";
import { bridge } from "@/lib/api";
import type { NewsEvent } from "@/lib/types";

// Economic calendar (ForexFactory feed via the bridge): upcoming and just-released news, like TradingView's
// calendar. High-impact events within 30 min are highlighted - the same events the agents' news filter avoids.

type Resp = { events: NewsEvent[]; fetched: number; error: string | null; currencies: string[] | null };
const IMPACT: Record<string, string> = { high: "Hög", medium: "Medel", low: "Låg", holiday: "Helgdag" };

const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });

// Day heading: "Idag", "Imorgon" or "Fredag 27 nov" - rows then only need the time, so nothing gets squeezed
function dayLabel(ts: number) {
  const d = new Date(ts * 1000);
  const start = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((start(d) - start(new Date())) / 86_400_000);
  if (diff === 0) return "Idag";
  if (diff === 1) return "Imorgon";
  if (diff === -1) return "Igår";
  const s = d.toLocaleDateString("sv-SE", { weekday: "long", day: "numeric", month: "short" });
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function NewsPanel() {
  const [r, setR] = useState<Resp | null>(null);
  const [impact, setImpact] = useState<"high" | "medium">("medium");
  // what moves your symbols (gold and bitcoin are both priced in dollars: USD news), or every currency
  const [mine, setMine] = useState(true);
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const load = () => bridge<Resp>(`news?days=7&impact=${impact}&past_hours=6&mine=${mine}`).then(setR).catch(() => {});
    load();
    const t = setInterval(() => { load(); setNow(Date.now() / 1000); }, 60_000);
    return () => clearInterval(t);
  }, [impact, mine]);
  if (!r) return <div className="empty">Laddar kalendern…</div>;
  return (
    <div className="news-panel">
      <div className="news-head">
        <div className="chips">
          <button className="chip" aria-pressed={impact === "high"} onClick={() => setImpact("high")}>Bara höga</button>
          <button className="chip" aria-pressed={impact === "medium"} onClick={() => setImpact("medium")}>Medel + höga</button>
          <button className="chip" aria-pressed={mine} onClick={() => setMine(!mine)}
            title="Bara nyheter som påverkar dina symboler. Guld och bitcoin prissätts i dollar, så det är USD-nyheterna. Klicka för alla valutor.">{mine ? `Guld & BTC (${r?.currencies?.join(", ") ?? "USD"})` : "Alla valutor"}</button>
        </div>
        {r.error && <span className="small muted" title={r.error}>Kalendern kunde inte uppdateras</span>}
      </div>
      <div className="news-src small muted">
        {mine ? "Bara det som påverkar guld och bitcoin – båda handlas i dollar, så det är USD-nyheterna." : "Alla valutor."}{" "}
        Från ForexFactorys ekonomiska kalender, uppdateras varje timme.
      </div>
      {r.events.length === 0 ? <div className="empty">{mine ? "Inga fler USD-nyheter den här veckan. Nästa veckas kalender kommer i helgen." : "Inga nyheter de närmaste dagarna"}</div> : (
        <ul className="news-list">
          {r.events.map((e, i) => {
            const soon = e.impact === "high" && e.ts - now < 30 * 60 && e.ts - now > -30 * 60;
            const day = dayLabel(e.ts);
            const newDay = i === 0 || dayLabel(r.events[i - 1].ts) !== day;
            return (
              <li key={`${e.ts}-${e.currency}-${e.title}`} className="news-item">
                {newDay && <div className="news-day">{day}</div>}
                <div className={`news-row ${e.ts < now ? "past" : ""} ${soon ? "soon" : ""}`}>
                  <span className={`news-imp ${e.impact}`} title={IMPACT[e.impact]} aria-label={`Påverkan: ${IMPACT[e.impact]}`} />
                  <span className="news-time num">{clock(e.ts)}</span>
                  <span className="news-cur">{e.currency}</span>
                  <span className="news-title" title={e.title}>{e.title}</span>
                  <span className="news-fc small muted num">{e.forecast ? `P ${e.forecast}` : ""}{e.previous ? ` · F ${e.previous}` : ""}</span>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
