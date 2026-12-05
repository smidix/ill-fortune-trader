"use client";
// Nattforskning (bridge/app/research.py): an unattended search for strategies while the owner sleeps. The AI proposes
// rule strategies, they are backtested and scored out-of-sample, the best are tweaked; at the end the few best run once
// on a LOCKED final period the search never saw. AI strategies get supervised blind tests: the AI checks them every
// few hours and continues, stops or adjusts them. Nothing here trades - candidates are saved to the Labb as ideas.
import { useCallback, useEffect, useMemo, useState } from "react";
import { bridge } from "@/lib/api";
import { num, pct, tone } from "@/lib/format";
import type { AIProviderId, AIProviderStatus, Strategy } from "@/lib/types";
import { day, r } from "./AILab";
import { DateField } from "./DateField";
import { Feed, type FeedItem } from "./Feed";
import { Help } from "./Help";
import { Segmented } from "./Segmented";
import { Select } from "./Select";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";

type Metrics = {
  count: number; win_rate: number; exp_r: number | null; pf: number | null; exp_in: number | null; exp_oos: number | null;
  n_oos: number; r_total: number; dd_r: number; losing_streak: number; trades_month: number; r_month: number;
  months_up: number; months: number; stress_exp?: number | null; error?: string;
};
type Item = {
  id: number; score: number; source: "ai" | "mutation" | "earlier"; idea?: string; error?: string | null; parent?: number | null;
  config: Strategy["config"]; metrics?: Metrics | null; final?: Metrics; verdict?: string;
  economics?: { risk_usd: number; drawdown_usd: number; r_month: number } | null; saved_as?: number;
};
type Slot = { root: number; sid: number; rid: number | null; variants: number; state: string;
  decisions: { beslut: string; motivering: string; rid: number; at: number; finished: boolean }[] };
type Progress = {
  phase: string; tried: number; ok: number; positive: number; best: { id: number; score: number; name: string } | null;
  ai_rounds: number; ai_errors: number; same?: number; earlier?: number; earlier_runs?: number[]; started: number; deadline: number; thought?: string; notes?: string[];
  log?: { t: number; text: string }[]; ai_track?: Slot[];
};
type Cfg = { hours: number; symbols: string[]; timeframes: string[]; templates: string[]; date_from: string; date_to: string;
  holdout_days: number; goal_usd: number; risk_usd: number; focus: string; provider: string; model: string | null;
  rule_track: boolean; ai_strategy_ids: number[]; check_hours: number; max_variants: number; min_trades: number };
type Run = {
  id: number; created_at: number; status: "running" | "done" | "cancelled" | "error"; config: Cfg; progress: Progress | null;
  report: { tried: number; promising: number; finals: number[]; notes?: string[]; error?: string; cancelled?: boolean;
    summary?: { rubrik?: string; sammanfattning?: string; nästa_steg?: string[]; error?: string } } | null;
  items?: Item[]; recent?: Item[]; finals?: Item[];
};

const TPL: Record<string, string> = { ema_cross: "EMA-kors", rsi_reversion: "RSI-reversion", breakout: "Utbrott", asia_sweep: "Asia-svep", custom: "Egen regel" };
const VERDICT: Record<string, string> = { lovande: "Lovande", "osäker": "Osäker", "håller inte": "Håller inte", "för lite data": "För lite data", fel: "Fel" };
const STATUS: Record<Run["status"], string> = { running: "Pågår", done: "Klar", cancelled: "Stoppad", error: "Fel" };
const iso = (d: Date) => d.toISOString().slice(0, 10);
const usd0 = (v: number) => `${Math.round(v).toLocaleString("sv-SE")} USD`;
const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });
const hoursUntil7 = () => {
  const n = new Date(), t = new Date(n);
  t.setHours(7, 0, 0, 0);
  if (t <= n) t.setDate(t.getDate() + 1);
  return Math.max(0.25, Math.round(((t.getTime() - n.getTime()) / 3600_000) * 4) / 4);
};
const describe = (c: Strategy["config"]) => `${TPL[c.template] ?? c.template ?? "?"} · ${c.symbol ?? "?"} ${c.timeframe ?? ""}`;
const params = (c: Strategy["config"]) => {
  const p = Object.entries(c.params ?? {}).map(([k, v]) => `${k} ${v}`);
  const rk = c.risk ?? ({} as Strategy["config"]["risk"]);
  const sl = rk.sl_mode === "swing" ? `SL swing ${rk.swing_bars}` : rk.sl_atr ? `SL ${num(rk.sl_atr, 2)} ATR` : "";
  const tp = rk.tp_r ? `TP ${num(rk.tp_r, 2)} R` : rk.tp_atr ? `TP ${num(rk.tp_atr, 2)} ATR` : "";
  const f = c.filters;
  const h = f && (f.hours_from !== 0 || f.hours_to !== 24) ? `kl ${f.hours_from}–${f.hours_to}` : "";
  return [...p, sl, tp, h].filter(Boolean).join(" · ");
};

export function Research({ strategies, onChanged }: { strategies: Strategy[]; onChanged: () => void }) {
  const toast = useToast();
  const [runs, setRuns] = useState<Run[]>([]);
  const [openId, setOpenId] = useState<number | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [form, setForm] = useState(false);

  const load = useCallback(() => {
    bridge<Run[]>("research?limit=20").then((x) => {
      setRuns(x);
      setOpenId((cur) => cur ?? x[0]?.id ?? null);
    }).catch(() => {});
  }, []);
  useEffect(() => {
    load();
    const iv = setInterval(load, 8000);
    return () => clearInterval(iv);
  }, [load]);
  useEffect(() => {
    if (!openId) return setRun(null);
    let gone = false;
    const get = () => bridge<Run>(`research/${openId}?items=40`).then((x) => !gone && setRun(x)).catch(() => {});
    get();
    const iv = setInterval(() => { if (!gone) get(); }, 5000);
    return () => { gone = true; clearInterval(iv); };
  }, [openId]);

  const running = runs.find((x) => x.status === "running");
  const showForm = form || (!running && runs.length === 0);

  return (
    <div className="rs">
      <section className="jcard rs-intro">
        <div className="row"><h2 style={{ margin: 0 }}>Nattforskning</h2><span className="spacer" />
          {!running && !showForm && <button className="btn btn-sm btn-primary" onClick={() => setForm(true)}>Ny körning</button>}</div>
        <p className="small muted">Starta på kvällen. AI:n föreslår regelstrategier, de backtestas och poängsätts på out-of-sample, de bästa
          justeras om och om igen. De sista dagarna av datan är <strong>låsta</strong> – sökningen ser dem aldrig. På morgonen körs bara de
          bästa kandidaterna där. Det är det enda resultatet du ska lita på. Den handlar aldrig och gör inga agenter.</p>
      </section>

      {showForm && <StartForm strategies={strategies} onCancel={runs.length ? () => setForm(false) : undefined}
        onStarted={(x) => { setForm(false); setOpenId(x.id); load(); toast("Nattforskningen har startat"); }} />}

      {runs.length > 1 && (
        <div className="rs-runs">
          {runs.map((x) => (
            <button key={x.id} className="chip" aria-pressed={x.id === openId} onClick={() => setOpenId(x.id)}>
              {day(x.created_at)} {clock(x.created_at)} · {STATUS[x.status]}{x.report?.promising ? ` · ${x.report.promising} lovande` : ""}
            </button>
          ))}
        </div>
      )}

      {run && <RunView run={run} strategies={strategies} onChanged={() => { load(); onChanged(); }} />}
    </div>
  );
}

// ---- start a night: few choices; everything is searched unless narrowed under "Avancerat" ---------------
function StartForm({ strategies, onStarted, onCancel }: { strategies: Strategy[]; onStarted: (r: Run) => void; onCancel?: () => void }) {
  const toast = useToast();
  const [meta, setMeta] = useState<{ symbols: string[]; timeframes: string[] }>({ symbols: [], timeframes: [] });
  const [providers, setProviders] = useState<AIProviderStatus[]>([]);
  const [busy, setBusy] = useState(false);
  const [adv, setAdv] = useState(false);
  const [f, setF] = useState({
    until7: true, hours: "8", symbols: [] as string[], timeframes: [] as string[], templates: Object.keys(TPL),
    from: iso(new Date(Date.now() - 365 * 86400_000)), to: "", holdout: "60", goal: "1000",
    focus: "", provider: "codex" as AIProviderId, model: "", rules: true, aiAuto: true, fresh: false, aiIds: [] as number[], check: "3", variants: "3",
    aiFrom: iso(new Date(Date.now() - 60 * 86400_000)),
  });
  useEffect(() => {
    bridge<{ symbols: string[]; timeframes: string[] }>("strategies/templates").then((t) => {
      const tfs = t.timeframes.filter((x) => x !== "M1");
      setMeta({ symbols: t.symbols, timeframes: tfs });
      // everything by default: every symbol, every timeframe from M5 to H4 (D1 gives too few trades in a year)
      setF((cur) => ({ ...cur, symbols: cur.symbols.length ? cur.symbols : t.symbols,
        timeframes: cur.timeframes.length ? cur.timeframes : tfs.filter((x) => x !== "D1" && x !== "W1" && x !== "MN1") }));
    }).catch(() => {});
    bridge<{ providers: AIProviderStatus[]; settings: { default_provider: AIProviderId } }>("ai/status").then((st) => {
      setProviders(st.providers);
      setF((cur) => ({ ...cur, provider: st.settings.default_provider }));
    }).catch(() => {});
  }, []);
  const models = (providers.find((x) => x.id === f.provider)?.models ?? []).filter((m) => m.id);
  const aiStrategies = strategies.filter((s) => s.config.template === "ai");
  const toggle = <K extends "symbols" | "timeframes" | "templates">(k: K, v: string) =>
    setF({ ...f, [k]: f[k].includes(v) ? f[k].filter((x) => x !== v) : [...f[k], v] });
  const n = (s: string) => Number(s.replace(",", ".").replace(/\s/g, ""));
  const hours = f.until7 ? hoursUntil7() : n(f.hours);

  const start = async () => {
    setBusy(true);
    try {
      onStarted(await bridge<Run>("research", { method: "POST", body: JSON.stringify({
        hours: f.until7 ? 8 : hours, until_hour: f.until7 ? 7 : undefined, symbols: f.symbols, timeframes: f.timeframes, templates: f.templates, date_from: f.from, date_to: f.to || undefined,
        holdout_days: n(f.holdout), goal_usd: n(f.goal) || 0, focus: f.focus,
        provider: f.provider, model: f.model || undefined, rule_track: f.rules, ai_auto: f.aiAuto, fresh: f.fresh, ai_strategy_ids: f.aiIds,
        ai_date_from: f.aiFrom, check_hours: n(f.check), max_variants: n(f.variants),
      }) }));
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  const nothing = !f.rules && !f.aiAuto && !f.aiIds.length;
  const narrowedAway = f.rules && (!f.symbols.length || !f.timeframes.length || !f.templates.length);

  return (
    <section className="jcard rs-form">
      <h3>Ny körning</h3>
      <p className="small muted">Den testar allt: {f.symbols.join(" och ") || "alla symboler"}, tidsramar {f.timeframes.join(", ") || "–"} och alla mallar –
        och skriver en egen AI-styrd strategi som blindtestas. Hela natten justerar den detaljer i de bästa för att hitta något ännu bättre.</p>
      <div className="lab-form2">
        <div className="field">
          <label className="lbl-help">Hur länge<Help>Sökningen stannar vid den tiden och kör slutprovet. Blindtester av AI-strategier som pågår då fortsätter som vanliga tester i Labb.</Help></label>
          <Segmented label="Hur länge" value={f.until7 ? "7" : "h"} onChange={(v) => setF({ ...f, until7: v === "7" })}
            options={[{ value: "7", label: `Till 07:00 (${num(hoursUntil7(), 1)} h)` }, { value: "h", label: "Antal timmar" }]} />
        </div>
        {!f.until7 && <div className="field"><label>Timmar (max 96)</label>
          <input className="input" inputMode="decimal" value={f.hours} onChange={(e) => setF({ ...f, hours: e.target.value })} /></div>}
        <div className="field">
          <label>AI som forskar</label>
          <Segmented label="AI" value={f.provider} onChange={(v: AIProviderId) => setF({ ...f, provider: v, model: "" })}
            options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
        </div>
        <div className="field"><label>Modell</label>
          <Select className="input" value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })}>
            <option value="">Standard</option>
            {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
          </Select></div>
        <div className="field">
          <label className="lbl-help">Månadsmål (USD)<Help>Påverkar inte sökningen. För varje kandidat visas vilken risk per affär som hade behövts för målet och hur stor den värsta nedgången då hade varit.</Help></label>
          <input className="input" inputMode="decimal" value={f.goal} onChange={(e) => setF({ ...f, goal: e.target.value })} />
        </div>
      </div>
      <div className="field">
        <label className="lbl-help">Fokus (valfritt)<Help>Säg om AI:n ska leta efter något särskilt, t.ex. "London-öppningen" eller "färre men större affärer". Tomt = den letar fritt.</Help></label>
        <textarea className="input" rows={2} value={f.focus} placeholder="Tomt = leta fritt"
          onChange={(e) => setF({ ...f, focus: e.target.value })} />
      </div>

      <button className="link-btn rs-adv" onClick={() => setAdv(!adv)}>{adv ? "Dölj avancerat" : "Avancerat – begränsa sökningen, välj egna AI-strategier"}</button>
      {adv && <div className="rs-advbox">
        <div className="set-row">
          <div><div className="set-label">Sök regelstrategier</div><div className="small muted">Hundratals varianter backtestas och justeras</div></div>
          <Toggle on={f.rules} onChange={(v) => setF({ ...f, rules: v })} label="Sök regelstrategier" />
        </div>
        {f.rules && <>
          <div className="rs-chips"><span className="small muted">Symboler</span>
            {meta.symbols.map((s) => <button key={s} className="chip" aria-pressed={f.symbols.includes(s)} onClick={() => toggle("symbols", s)}>{s}</button>)}</div>
          <div className="rs-chips"><span className="small muted">Tidsramar</span>
            {meta.timeframes.map((s) => <button key={s} className="chip" aria-pressed={f.timeframes.includes(s)} onClick={() => toggle("timeframes", s)}>{s}</button>)}</div>
          <div className="rs-chips"><span className="small muted">Mallar</span>
            {Object.entries(TPL).map(([k, v]) => <button key={k} className="chip" aria-pressed={f.templates.includes(k)} onClick={() => toggle("templates", k)}>{v}</button>)}</div>
          <div className="lab-form2">
            <div className="field"><label>Data från</label><DateField value={f.from} min="2015-01-01" max={f.to || undefined} onChange={(v) => v && setF({ ...f, from: v })} /></div>
            <div className="field"><label>Till</label><DateField value={f.to} min={f.from} clearable placeholder="Idag" onChange={(v) => setF({ ...f, to: v })} /></div>
            <div className="field">
              <label className="lbl-help">Låst slutperiod<Help>De sista dagarna av perioden. Sökningen ser dem aldrig – bara de bästa kandidaterna körs där en gång på slutet. Ju längre, desto säkrare svar.</Help></label>
              <Segmented label="Låst slutperiod" value={f.holdout} onChange={(v) => setF({ ...f, holdout: v })}
                options={[{ value: "30", label: "30 d" }, { value: "60", label: "60 d" }, { value: "90", label: "90 d" }]} />
            </div>
          </div>
          <div className="set-row">
            <div><div className="set-label lbl-help">Börja om från noll<Help>Normalt minns sökningen tidigare nätter på samma period: det som redan testats hoppas över, de bästa därifrån testas om på den nya perioden som startpunkt och AI:ns lärdomar följer med. Slå på för att glömma allt och söka helt från början.</Help></div>
              <div className="small muted">Glöm tidigare nätters tester</div></div>
            <Toggle on={f.fresh} onChange={(v) => setF({ ...f, fresh: v })} label="Börja om från noll" />
          </div>
        </>}
        <div className="set-row">
          <div><div className="set-label lbl-help">AI:n skriver en egen AI-strategi<Help>När regelsökningen hittat något skriver AI:n en AI-styrd strategi utifrån det och blindtestar den. Ett blindtest tar många timmar – det som inte hinner bli klart fortsätter i Labb.</Help></div>
            <div className="small muted">Blindtestas och övervakas under natten</div></div>
          <Toggle on={f.aiAuto} onChange={(v) => setF({ ...f, aiAuto: v })} label="AI:n skriver en egen AI-strategi" />
        </div>
        {aiStrategies.length > 0 && <>
          <div className="small muted">Övervaka också dina egna AI-strategier (upp till tre):</div>
          <div className="rs-chips">
            {aiStrategies.map((s) => (
              <button key={s.id} className="chip" aria-pressed={f.aiIds.includes(s.id)}
                onClick={() => setF({ ...f, aiIds: f.aiIds.includes(s.id) ? f.aiIds.filter((x) => x !== s.id) : [...f.aiIds, s.id].slice(-3) })}>{s.name}</button>
            ))}
          </div>
        </>}
        {(f.aiAuto || f.aiIds.length > 0) && <div className="lab-form2">
          <div className="field"><label>Blindtest från</label><DateField value={f.aiFrom} min="2015-01-01" onChange={(v) => v && setF({ ...f, aiFrom: v })} /></div>
          <div className="field"><label className="lbl-help">Titta till var<Help>Så ofta AI:n tittar på ett pågående blindtest och bestämmer: fortsätt, stoppa eller justera (sparar en ny version och testar den i stället).</Help></label>
            <Segmented label="Titta till var" value={f.check} onChange={(v) => setF({ ...f, check: v })}
              options={[{ value: "1", label: "1 h" }, { value: "3", label: "3 h" }, { value: "6", label: "6 h" }]} /></div>
          <div className="field"><label>Max justeringar</label>
            <Segmented label="Max justeringar" value={f.variants} onChange={(v) => setF({ ...f, variants: v })}
              options={[{ value: "0", label: "0" }, { value: "1", label: "1" }, { value: "3", label: "3" }, { value: "5", label: "5" }]} /></div>
        </div>}
      </div>}

      <div className="row rs-actions">
        <span className="small muted">Stannar {f.until7 ? "kl 07:00" : `om ${num(hours, 1)} h`}. En driftsättning av bridgen avbryter körningen.</span>
        <span className="spacer" />
        {onCancel && <button className="btn" onClick={onCancel}>Avbryt</button>}
        <button className="btn btn-primary" disabled={busy || nothing || narrowedAway} onClick={start}>{busy ? "Startar…" : "Starta"}</button>
      </div>
    </section>
  );
}

// ---- a night: live progress, then the report -----------------------------------------------------------
function RunView({ run, strategies, onChanged }: { run: Run; strategies: Strategy[]; onChanged: () => void }) {
  const toast = useToast();
  const p = run.progress;
  const now = Date.now() / 1000;
  const frac = p ? Math.min(1, Math.max(0, (now - p.started) / Math.max(1, p.deadline - p.started))) : 0;
  const feed: FeedItem[] = useMemo(() => (p?.log ?? []).map((x, i) => ({
    key: `${x.t}-${i}`, ts: x.t, label: x.text.startsWith("AI:") ? "AI" : "Händelse", tone: x.text.startsWith("AI:") ? "ai" : "info",
    text: x.text.replace(/^AI:\s*/, ""),
  })), [p?.log]);
  const name = (sid: number) => strategies.find((s) => s.id === sid)?.name ?? `Strategi ${sid}`;
  const stop = async () => {
    if (!confirm("Stoppa nattforskningen? Slutprovet på den låsta perioden körs inte.")) return;
    try { await bridge(`research/${run.id}/stop`, { method: "POST" }); toast("Stoppas…"); onChanged(); } catch (e) { toast((e as Error).message, true); }
  };
  const save = async (it: Item) => {
    try {
      const st = await bridge<Strategy>(`research/items/${it.id}/save`, { method: "POST" });
      toast(`${st.name} sparad i Labb under Idé`);
      onChanged();
    } catch (e) { toast((e as Error).message, true); }
  };
  const summ = run.report?.summary;
  const items = (run.items ?? []).filter((x) => !x.error);

  return (
    <>
      <section className="jcard rs-status">
        <div className="row">
          <h3 style={{ margin: 0 }}>{STATUS[run.status]}{run.status === "running" && p ? ` · till ${clock(p.deadline)}` : ""}</h3>
          <span className="spacer" />
          {run.status === "running" && <button className="btn btn-sm" onClick={stop}>Stoppa</button>}
        </div>
        {run.status === "running" && <div className="ailab-bar"><span style={{ width: `${frac * 100}%` }} /></div>}
        {run.report?.error && <p className="neg small">{run.report.error}</p>}
        <div className="rs-kpis">
          <div><span className="muted small">Provade</span><strong>{p?.tried ?? 0}</strong>{p?.same ? <span className="small muted">+{p.same} utan ändring</span> : null}{p?.earlier ? <span className="small muted">{p.earlier} kända från tidigare nätter</span> : null}</div>
          <div><span className="muted small">Plus i sökningen</span><strong>{p?.positive ?? 0}</strong></div>
          <div><span className="muted small">AI-rundor</span><strong>{p?.ai_rounds ?? 0}</strong>{p?.ai_errors ? <span className="small neg">{p.ai_errors} fel</span> : null}</div>
          <div><span className="muted small">Bästa poäng</span><strong className={tone(p?.best?.score ?? 0)}>{p?.best ? num(p.best.score, 3) : "–"}</strong></div>
        </div>
        {p?.thought && run.status === "running" && <p className="small rs-thought"><span className="muted">AI tänker: </span>{p.thought}</p>}
        {feed.length > 0 && <Feed items={feed} height={150} />}
      </section>

      {summ && !summ.error && (
        <section className="jcard rs-summary">
          <h3>{summ.rubrik}</h3>
          <p className="small">{summ.sammanfattning}</p>
          {!!summ.nästa_steg?.length && <ul className="small">{summ.nästa_steg.map((x, i) => <li key={i}>{x}</li>)}</ul>}
        </section>
      )}

      {!!run.finals?.length && (
        <section className="jcard">
          <h3>Slutprov på den låsta perioden</h3>
          <p className="small muted">De bästa från sökningen, körda en gång på {run.config.holdout_days} dagar som sökningen aldrig såg.</p>
          <div className="rs-finals">
            {run.finals.map((it) => <FinalCard key={it.id} it={it} cfg={run.config} onSave={() => save(it)} />)}
          </div>
        </section>
      )}

      {!!p?.ai_track?.length && (
        <section className="jcard">
          <h3>AI-strategier</h3>
          {p.ai_track.map((s) => (
            <div key={s.root} className="rs-slot">
              <div className="row"><strong>{name(s.sid)}</strong>{s.sid !== s.root && <span className="small muted">från {name(s.root)}</span>}<span className="spacer" />
                <span className="pill">{{ waiting: "Väntar", running: s.rid ? `Test #${s.rid} pågår` : "Pågår", done: "Klar", stopped: "Stoppad" }[s.state] ?? s.state}</span></div>
              {s.decisions.slice().reverse().map((d, i) => (
                <div key={i} className="small rs-decision"><span className={`pill v-${d.beslut === "fortsätt" ? "fortsätt" : d.beslut === "justera" ? "justera" : "släng"}`}>
                  {{ fortsätt: "Fortsätt", stoppa: "Stoppa", justera: "Justera" }[d.beslut] ?? d.beslut}</span>
                  <span className="muted">{clock(d.at)} · #{d.rid}</span> {d.motivering}</div>
              ))}
            </div>
          ))}
          <p className="small muted">Testerna finns också i Labb under Testas / Att bedöma.</p>
        </section>
      )}

      {items.length > 0 && (
        <section className="jcard">
          <h3>Topplista från sökningen</h3>
          <p className="small muted">Poäng = resultat per affär (R) i den sämre av första delen och out-of-sample, nedskalat vid få affärer och om den inte tål 1,5× spread. Den låsta perioden är inte med här.</p>
          <div className="lab-list">
            {items.slice(0, 30).map((it, i) => (
              <div key={it.id} className="lab-row rs-row">
                <span className="small muted">{i + 1}</span>
                <div className="lab-name"><strong>{describe(it.config)}</strong><span className="small muted">{params(it.config) || it.idea}</span></div>
                <div className="lab-num"><span className="muted small">Poäng</span><strong className={tone(it.score)}>{num(it.score, 3)}</strong></div>
                <div className="lab-num"><span className="muted small">Out-of-sample</span><strong className={tone(it.metrics?.exp_oos ?? 0)}>{r(it.metrics?.exp_oos)}</strong></div>
                <div className="lab-num"><span className="muted small">Affärer</span><strong>{it.metrics?.count ?? 0}</strong><span className="small muted">{num(it.metrics?.trades_month ?? 0, 1)}/mån</span></div>
                {it.saved_as ? <span className="pill">Sparad</span> : <button className="btn btn-sm" onClick={() => save(it)}>Spara</button>}
              </div>
            ))}
          </div>
        </section>
      )}

      {!!(p?.notes?.length ?? run.report?.notes?.length) && (
        <section className="jcard">
          <h3>AI:ns lärdomar</h3>
          <ul className="small">{(p?.notes ?? run.report?.notes ?? []).map((x, i) => <li key={i}>{x}</li>)}</ul>
        </section>
      )}
    </>
  );
}

function FinalCard({ it, cfg, onSave }: { it: Item; cfg: Cfg; onSave: () => void }) {
  const f = it.final;
  const e = it.economics;
  const v = it.verdict ?? "fel";
  return (
    <div className={`rs-final v-${v.replace(/ /g, "-")}`}>
      <div className="row"><strong>{describe(it.config)}</strong><span className="spacer" /><span className={`pill rs-v-${v.replace(/ /g, "-")}`}>{VERDICT[v] ?? v}</span></div>
      <span className="small muted">{params(it.config)}</span>
      {f?.error ? <p className="small neg">{f.error}</p> : f && (
        <dl className="rs-dl">
          <dt>Låst period</dt><dd className={tone(f.exp_r ?? 0)}>{r(f.exp_r)} / affär · {f.count} affärer</dd>
          <dt>Träffsäkerhet</dt><dd>{pct(f.win_rate)} · PF {f.pf == null ? "–" : num(f.pf)}</dd>
          <dt>Sökningen</dt><dd className={tone(it.metrics?.exp_oos ?? 0)}>{r(it.metrics?.exp_oos)} out-of-sample · {it.metrics?.count} affärer</dd>
          <dt>Värsta nedgång</dt><dd>{num(f.dd_r, 1)} R · {f.losing_streak} förluster i rad</dd>
          <dt>Per månad</dt><dd className={tone(f.r_month)}>{r(f.r_month)} · {num(f.trades_month, 1)} affärer</dd>
        </dl>
      )}
      {e ? <p className="small rs-econ">För {usd0(cfg.goal_usd)}/mån hade det krävt ≈ <strong>{usd0(e.risk_usd)}</strong> risk per affär – med en värsta nedgång på ≈ <strong className="neg">{usd0(e.drawdown_usd)}</strong>.</p>
        : <p className="small muted rs-econ">Inget plus per månad – månadsmålet går inte att räkna.</p>}
      <div className="row">{it.saved_as ? <span className="small muted">Sparad i Labb</span> : <button className="btn btn-sm btn-primary" onClick={onSave}>Spara som strategi</button>}</div>
    </div>
  );
}
