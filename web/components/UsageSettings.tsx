"use client";
import { useEffect, useState } from "react";
import { bridge } from "@/lib/api";
import { Help } from "./Help";
import { Segmented } from "./Segmented";

// Inställningar → Förbrukning: what the AI has used. Claude and ChatGPT run on the owner's plans (no bill per
// message), so for them it shows tokens, answers and - for Claude - the API-equivalent value, plus the plan's
// limits when the CLI reports them. The realtime voice is billed per token on the OpenAI API: real cost in USD.

type Row = { kind: string; provider: string; n: number; input: number; output: number; cached: number; cost: number };
type Limit = { ts: number; info: Record<string, unknown> } | null;
type Usage = { periods: Record<"today" | "d7" | "month" | "d30", Row[]>; limits: { claude: Limit; codex: Limit }; realtime_model: string };
type Period = "today" | "d7" | "month" | "d30";

const tok = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1).replace(".", ",")} M` : n >= 1e3 ? `${Math.round(n / 1e3)} k` : String(n));
const usd = (n: number) => `${n < 10 ? n.toFixed(2) : n.toFixed(0)} US$`.replace(".", ",");
const sek = (n: number) => `≈ ${Math.round(n * 10.5)} kr`;
const when = (ts: number) => new Date(ts * 1000).toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

/** The plan's limits, in whichever shape the CLI reported them. */
function LimitView({ name, l }: { name: string; l: Limit }) {
  if (!l?.info) {
    return (
      <div className="set-row">
        <div>
          <div className="set-label">{name}</div>
          <div className="small muted">Ingen gränsinfo rapporterad än – visas efter nästa svar om {name === "Claude" ? "Claude Code" : "Codex"} skickar den.</div>
        </div>
      </div>
    );
  }
  const info = l.info as Record<string, unknown>;
  // Codex: { primary: { used_percent, window_minutes, resets_at|resets_in_seconds }, secondary: {...} }
  const windows = (["primary", "secondary"] as const)
    .map((k) => info[k] as Record<string, number> | undefined)
    .filter(Boolean)
    .map((w) => ({
      pct: Number(w!.used_percent ?? 0),
      label: w!.window_minutes ? (w!.window_minutes >= 1440 ? `${Math.round(w!.window_minutes / 1440)} dagar` : `${Math.round(w!.window_minutes / 60)} h`) : "",
      reset: w!.resets_at ? Number(w!.resets_at) : w!.resets_in_seconds ? l.ts + Number(w!.resets_in_seconds) : 0,
    }));
  // Claude: { status, rateLimitType, utilization?, resetsAt? }
  if (!windows.length) {
    const util = info.utilization ?? info.usedPercent;
    const pct = typeof util === "number" ? (util <= 1 ? util * 100 : util) : null;
    const type = String(info.rateLimitType ?? info.type ?? "");
    windows.push({
      pct: pct ?? NaN,
      label: type === "five_hour" ? "5 h" : type === "seven_day" ? "7 dagar" : type.replace(/_/g, " "),
      reset: Number(info.resetsAt ?? 0),
    });
  }
  const status = String(info.status ?? "");
  return (
    <div className="set-row us-limit">
      <div>
        <div className="set-label">{name}</div>
        <div className="small muted">
          {status === "rejected" ? "Gränsen är nådd – svar kan nekas tills den återställs." : status === "allowed_warning" ? "Nära gränsen." : "Inom gränsen."} Rapporterat {when(l.ts)}.
        </div>
      </div>
      <div className="us-bars">
        {windows.map((w, i) => (
          <div key={i} className="us-bar">
            <div className="row small"><span className="muted">{w.label || "Gräns"}</span><span className="spacer" /><strong>{Number.isNaN(w.pct) ? "–" : `${Math.round(w.pct)} %`}</strong></div>
            <div className="us-track"><span style={{ width: `${Number.isNaN(w.pct) ? 0 : Math.min(100, w.pct)}%` }} className={w.pct >= 90 ? "hot" : ""} /></div>
            {w.reset > 0 && <div className="small muted">Återställs {when(w.reset)}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}

export function UsageSettings() {
  const [u, setU] = useState<Usage | null>(null);
  const [period, setPeriod] = useState<Period>("month");
  useEffect(() => {
    const load = () => bridge<Usage>("usage").then(setU).catch(() => {});
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, []);
  if (!u) return <section className="jcard"><div className="empty">Laddar…</div></section>;
  const rows = u.periods[period] ?? [];
  const sum = (f: (r: Row) => boolean) =>
    rows.filter(f).reduce((a, r) => ({ n: a.n + r.n, input: a.input + r.input + r.cached, output: a.output + r.output, cost: a.cost + r.cost }), { n: 0, input: 0, output: 0, cost: 0 });
  const claude = sum((r) => r.provider === "claude");
  const codex = sum((r) => r.provider === "codex");
  const agents = sum((r) => r.kind === "agent");
  const voice = sum((r) => r.kind === "realtime");
  const stt = sum((r) => r.kind === "transcribe");
  const voiceCost = voice.cost + stt.cost;

  return (
    <>
      <section className="jcard">
        <div className="row set-head">
          <h2>Förbrukning</h2>
          <span className="spacer" />
          <Segmented label="Period" value={period} onChange={setPeriod}
            options={[{ value: "today", label: "Idag" }, { value: "d7", label: "7 d" }, { value: "month", label: "Månad" }, { value: "d30", label: "30 d" }]} />
        </div>
        <div className="us-grid">
          <div className="us-card">
            <div className="us-k lbl-help">Realtidsröst<Help>Faktisk kostnad på ditt OpenAI API-konto: ljud in och ut i röstsamtalen plus transkriberingen av det du säger. Räknat från OpenAI:s listpriser för {u.realtime_model}.</Help></div>
            <div className="us-v">{usd(voiceCost)}</div>
            <div className="small muted">{sek(voiceCost)} · {voice.n} svar</div>
          </div>
          <div className="us-card">
            <div className="us-k lbl-help">Claude<Help>Ingår i din Claude-prenumeration – du betalar inget extra per meddelande. ”API-värde” är vad samma förbrukning hade kostat via API:t, bra för att jämföra hur mycket du använder.</Help></div>
            <div className="us-v">{claude.n} svar</div>
            <div className="small muted">{tok(claude.input)} in · {tok(claude.output)} ut · API-värde {usd(claude.cost)}</div>
          </div>
          <div className="us-card">
            <div className="us-k lbl-help">ChatGPT<Help>Ingår i din ChatGPT-prenumeration. Codex rapporterar tokens men ingen kostnad.</Help></div>
            <div className="us-v">{codex.n} svar</div>
            <div className="small muted">{tok(codex.input)} in · {tok(codex.output)} ut</div>
          </div>
          <div className="us-card">
            <div className="us-k lbl-help">Agenter<Help>AI-anrop från agenterna (AI-filter och AI-styrda strategier), via samma prenumerationer.</Help></div>
            <div className="us-v">{agents.n} anrop</div>
            <div className="small muted">{tok(agents.input)} in · {tok(agents.output)} ut</div>
          </div>
        </div>
      </section>

      <section className="jcard">
        <h2>Prenumerationernas gränser</h2>
        <p className="small muted set-lead">Claude- och ChatGPT-planerna har tidsfönster med en gräns för hur mycket du kan använda. Visas när Claude Code eller Codex rapporterar dem efter ett svar.</p>
        <LimitView name="Claude" l={u.limits.claude} />
        <LimitView name="ChatGPT" l={u.limits.codex} />
      </section>
    </>
  );
}
