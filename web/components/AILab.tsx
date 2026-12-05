"use client";
// Blind test + lessons for an AI strategy (template "ai"). The bridge runs the test in the background
// (bridge/app/aitrader.py); this polls its progress and shows the learning part vs the frozen test part.
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { bridge } from "@/lib/api";
import { num, time as fmtTime, tone, usd } from "@/lib/format";
import type { AILesson, AIProviderStatus, AITestFeed, AITestRun, AITestStats, Strategy } from "@/lib/types";
import { Feed, type FeedItem } from "./Feed";
import { Select } from "./Select";
import { Help } from "./Help";
import { IconTrash } from "./Icons";
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";
import { DateField } from "./DateField";

export const day = (ts: number) => new Date(ts * 1000).toLocaleDateString("sv-SE");
const iso = (d: Date) => d.toISOString().slice(0, 10);
export const r = (v: number | null | undefined) => (v == null ? "–" : `${v > 0 ? "+" : ""}${num(v)} R`);
export const dur = (min: number) => (min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${min % 60 ? `${min % 60} min` : ""}`.trim());
const STATUS: Record<AITestRun["status"], string> = { running: "Pågår", done: "Klart", error: "Fel", cancelled: "Avbrutet" };

const HELP: Record<string, ReactNode> = {
  blind: "AI:n får inte veta vilket instrument det är, vilka datum det gäller eller den riktiga prisnivån (priserna skalas om). Den kan alltså inte minnas hur det gick – bara läsa mönstren. Den ser bara staplar som redan har stängt.",
  split: "Första delen: AI:n handlar och skriver en lärdom efter varje affär. Vid gränsen sammanfattas lärdomarna till principer och fryses. Andra delen (testdelen) handlar den med principerna utan att lära sig mer – det är bara den delen som säger om det håller på ny data.",
  estimate: "Testet går igenom hela perioden. Varje gång AI:n tillfrågas (och varje granskning efter en affär) är ett anrop som tar några sekunder och drar av din AI-prenumeration. Siffran räknas fram från perioden och strategins inställning för när AI:n tillfrågas.",
  model: "Tomt = modellen i Inställningar → AI. En snabbare modell (t.ex. haiku) gör testet snabbare men fattar ofta sämre beslut – testa helst med samma modell som agenten ska använda live.",
};

export function Stats({ label, s, help }: { label: string; s: AITestStats; help?: ReactNode }) {
  return (
    <div className="kpis">
      <div className="kpi"><div className="kpi-label lbl-help">{label}{help && <Help>{help}</Help>}</div><div className={`kpi-value ${tone(s.expectancy_r ?? 0)}`}>{r(s.expectancy_r)}</div><div className="kpi-sub">förväntan per affär</div></div>
      <div className="kpi"><div className="kpi-label">Affärer</div><div className="kpi-value">{s.count}</div><div className="kpi-sub">{Math.round(s.win_rate * 100)} % vinnare</div></div>
      <div className="kpi"><div className="kpi-label">Netto</div><div className={`kpi-value ${tone(s.net)}`}>{usd(s.net, true)}</div><div className="kpi-sub">PF {s.profit_factor ?? "–"}</div></div>
      <div className="kpi"><div className="kpi-label">Max drawdown</div><div className="kpi-value neg">{usd(s.max_drawdown ? -s.max_drawdown : 0)}</div></div>
    </div>
  );
}

const ACTION: Record<string, [string, FeedItem["tone"]]> = {
  buy: ["Köp", "buy"], sell: ["Sälj", "sell"], hold: ["Avvaktar", "muted"], close: ["Stänger", "ai"], move_sl: ["Flyttar SL", "ai"],
};
export const testFeed = (f: AITestFeed[] = []): FeedItem[] => f.map((x, i) => {
  if (x.kind === "ai") {
    const [label, tone] = ACTION[x.action ?? ""] ?? ["AI", "ai"];
    return { key: i, ts: x.t, label, tone, text: x.text };
  }
  if (x.kind === "trade") return { key: i, ts: x.t, label: "Affär", tone: (x.r ?? 0) > 0 ? "good" : "bad", text: x.text };
  if (x.kind === "lesson") return { key: i, ts: x.t, label: "Lärdom", tone: "info", text: x.text };
  return { key: i, ts: x.t, label: "Info", tone: "info", text: x.text };
});

/** Elapsed, time left and share done of a running test (the rate so far, extrapolated). */
export function testTiming(run: AITestRun, now = Date.now() / 1000) {
  const p = run.progress;
  const frac = p ? p.done / Math.max(1, p.total) : 0;
  const elapsed = Math.max(0, now - run.created_at);
  const left = frac > 0.01 ? (elapsed * (1 - frac)) / frac : null;
  return { frac, elapsedMin: Math.round(elapsed / 60), leftMin: left == null ? null : Math.max(1, Math.round(left / 60)) };
}

/** Progress of a running blind test: bar, phase, time left, live statistics, pause/continue and stop. */
export function TestProgress({ run, onChanged }: { run: AITestRun; onChanged: () => void }) {
  const toast = useToast();
  const p = run.progress;
  const { frac, elapsedMin, leftMin } = testTiming(run);
  const send = async (path: string, ok: string) => {
    try {
      await bridge(path, { method: "POST" });
      toast(ok);
      onChanged();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  if (!p) return <div className="ailab-run"><strong>Startar…</strong><span className="small muted">Hämtar historiken och förbereder testet.</span><div className="ailab-bar ailab-bar-wait"><span /></div></div>;
  const part = (k: "train" | "test") => {
    const n = p.trades[k];
    return (
      <div className="kpi">
        <div className="kpi-label">{k === "train" ? "Inlärningsdelen" : "Testdelen (fryst)"}</div>
        <div className={`kpi-value ${tone(p.r?.[k] ?? 0)}`}>{n ? r(p.r?.[k] ?? 0) : "–"}</div>
        <div className="kpi-sub">{n} affärer{n ? ` · ${Math.round(((p.wins?.[k] ?? 0) / n) * 100)} % vinnare · ` : ""}{n ? <span className={tone(p.net[k])}>{usd(p.net[k], true)}</span> : ""}</div>
      </div>
    );
  };
  return (
    <div className="ailab-run">
      <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
        <strong>{p.paused ? "Pausat" : p.phase === "train" ? "Lär sig (inlärningsdelen)" : "Testar med frysta principer"}</strong>
        <span className="small muted">
          {Math.round(frac * 100)} % · körts {dur(elapsedMin)}{p.paused ? "" : leftMin != null ? ` · ≈ ${dur(leftMin)} kvar` : " · räknar ut tid kvar…"}
          {p.bar_time ? ` · är framme vid ${day(p.bar_time)}` : ""}
        </span>
        <span className="spacer" />
        {p.paused
          ? <button className="btn btn-sm btn-primary" onClick={() => send(`ai-tests/${run.id}/pause?resume=true`, "Testet fortsätter")}>Fortsätt</button>
          : <button className="btn btn-sm" onClick={() => send(`ai-tests/${run.id}/pause`, "Testet pausas efter pågående anrop")}>Pausa</button>}
        <button className="btn btn-sm" onClick={() => confirm("Stoppa testet? Resultatet för det som hunnit köras sparas.") && send(`ai-tests/${run.id}/cancel`, "Testet stoppas")}>Stoppa</button>
      </div>
      <div className={`ailab-bar ${p.paused ? "paused" : ""}`}><span style={{ width: `${frac * 100}%` }} /></div>
      <div className="kpis">
        {part("train")}
        {part("test")}
        <div className="kpi"><div className="kpi-label">AI-anrop</div><div className="kpi-value">{(p.calls.train + p.calls.test).toLocaleString("sv-SE")}</div><div className="kpi-sub">{p.lessons} lärdomar{p.open ? ` · position öppen (${p.open.side === "buy" ? "köp" : "sälj"})` : ""}</div></div>
      </div>
      {p.feed ? <Feed items={testFeed(p.feed)} empty="Väntar på AI:ns första beslut…" />
        : p.last && <div className="small"><span className="muted">Senaste beslut: </span>{p.last}</div>}
    </div>
  );
}

export function AILab({ strategy, onClose, onChanged }: { strategy: Strategy; onClose: () => void; onChanged: () => void }) {
  const toast = useToast();
  const today = new Date();
  const [form, setForm] = useState({
    from: iso(new Date(today.getTime() - 30 * 86400_000)), to: "", train: 0.5, blind: true, model: "",
  });
  const [est, setEst] = useState<{ decisions: number; bars: number; calls: number; minutes: number } | null>(null);
  const [estErr, setEstErr] = useState("");
  const [busy, setBusy] = useState<"" | "est" | "start">("");
  const [runs, setRuns] = useState<AITestRun[]>([]);
  const [open, setOpen] = useState<AITestRun | null>(null);
  const [lessons, setLessons] = useState<AILesson[]>([]);
  const ai = strategy.config.ai_strategy;
  const [models, setModels] = useState<{ id: string; label: string }[]>([]);
  useEffect(() => {
    bridge<{ providers: AIProviderStatus[] }>("ai/status")
      .then((st) => setModels((st.providers.find((x) => x.id === (ai?.provider ?? "claude"))?.models ?? []).filter((m) => m.id)))
      .catch(() => {});
  }, [ai?.provider]);

  const body = () => ({
    strategy_id: strategy.id, date_from: form.from, date_to: form.to || undefined, train_share: form.train,
    blind: form.blind, model: form.model.trim() || undefined,
  });
  const loadRuns = useCallback(() => bridge<AITestRun[]>(`ai-tests?strategy_id=${strategy.id}`).then(setRuns).catch(() => {}), [strategy.id]);
  const loadLessons = useCallback(() => bridge<AILesson[]>(`strategies/${strategy.id}/lessons?limit=200`).then(setLessons).catch(() => {}), [strategy.id]);
  const loadRun = useCallback((id: number) => bridge<AITestRun>(`ai-tests/${id}`).then(setOpen).catch(() => {}), []);

  useEffect(() => {
    loadRuns();
    loadLessons();
  }, [loadRuns, loadLessons]);
  // follow a running test: the list always, the opened test only while it runs (so an older one stays open)
  const anyRunning = runs.some((x) => x.status === "running");
  const openId = open?.id;
  const openRunning = open?.status === "running";
  useEffect(() => {
    if (!anyRunning && !openRunning) return;
    const iv = setInterval(() => {
      loadRuns();
      loadLessons();
      if (openRunning && openId) loadRun(openId);
    }, 3000);
    return () => clearInterval(iv);
  }, [anyRunning, openRunning, openId, loadRun, loadRuns, loadLessons]);
  useEffect(() => {
    if (!open && runs[0]) loadRun(runs[0].id);
  }, [open, runs, loadRun]);

  // the estimate follows the chosen period by itself
  useEffect(() => {
    if (!form.from) return;
    let gone = false;
    setEst(null);
    setEstErr("");
    const tm = setTimeout(async () => {
      setBusy((b) => b || "est");
      try {
        const e = await bridge<{ decisions: number; bars: number; calls: number; minutes: number }>("ai-tests/estimate", { method: "POST", body: JSON.stringify(body()) });
        if (!gone) setEst(e);
      } catch (e) {
        if (!gone) setEstErr((e as Error).message);
      } finally {
        setBusy((b) => (b === "est" ? "" : b));
      }
    }, 500);
    return () => { gone = true; clearTimeout(tm); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [form.from, form.to, strategy.id]);
  const start = async () => {
    setBusy("start");
    try {
      const run = await bridge<AITestRun>("ai-tests", { method: "POST", body: JSON.stringify(body()) });
      setOpen(run);
      loadRuns();
      toast("Blindtestet har startat – det körs i bakgrunden");
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy("");
    }
  };
  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    try {
      await fn();
      if (ok) toast(ok);
      loadLessons();
      loadRuns();
      if (open) loadRun(open.id);
      onChanged();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const res = open?.result;
  const p = open?.progress;
  const active = lessons.filter((l) => l.active);
  return (
    <section className="jcard ag-editor ailab">
      <div className="jcard-head" style={{ padding: 0, marginBottom: 6 }}>
        <h2>Blindtest &amp; lärdomar · {strategy.name}</h2>
        <button className="btn btn-sm" onClick={onClose}>Stäng</button>
      </div>
      <p className="small muted set-lead">
        {strategy.config.symbol} {strategy.config.timeframe} · AI:n frågas {ai?.trigger === "events" ? "vid händelser (strukturbrott, FVG, EMA 50, öppen position)" : "vid varje stängd stapel"} ·{" "}
        {ai?.learn === false ? "lär sig inte" : "lär sig av sina affärer"} · {ai?.knowledge?.length ?? 0} avsnitt i kunskapsbanken · {active.length} aktiva lärdomar
      </p>

      <h3 className="ag-h">Nytt blindtest</h3>
      <div className="ag-grid">
        <div className="field">
          <label>Från datum</label>
          <DateField value={form.from} min="2015-01-01" onChange={(v) => { setForm({ ...form, from: v }); setEst(null); }} />
        </div>
        <div className="field">
          <label>Till datum</label>
          <DateField value={form.to} clearable placeholder="Idag" onChange={(v) => { setForm({ ...form, to: v }); setEst(null); }} />
          <span className="small muted">Tomt = idag</span>
        </div>
        <div className="field">
          <label className="lbl-help">Inlärningsdel<Help>{HELP.split}</Help></label>
          <Segmented label="Inlärningsdel" value={String(form.train)} onChange={(v) => setForm({ ...form, train: Number(v) })}
            options={[{ value: "0.3", label: "30 %" }, { value: "0.5", label: "50 %" }, { value: "0.7", label: "70 %" }]} />
        </div>
        <div className="field">
          <label className="lbl-help">Modell<Help>{HELP.model}</Help></label>
          <Select className="input" value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })}>
            <option value="">Standard (Inställningar → AI)</option>
            {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
          </Select>
        </div>
        <div className="field">
          <label className="lbl-help">Blint<Help>{HELP.blind}</Help></label>
          <Toggle on={form.blind} onChange={(v) => setForm({ ...form, blind: v })} label="Dölj instrument, datum och prisnivå" />
        </div>
      </div>
      <div className="ailab-est">
        <span className="lbl-help small muted">Testet kör hela perioden<Help>{HELP.estimate}</Help></span>
        {estErr ? <span className="neg">{estErr}</span>
          : est ? <span>≈ <strong>{est.calls.toLocaleString("sv-SE")}</strong> AI-anrop · tar ungefär <strong>{dur(est.minutes)}</strong></span>
          : <span className="muted">Räknar…</span>}
      </div>
      <div className="row ag-actions">
        <span className="spacer" />
        <button className="btn btn-primary" onClick={start} disabled={busy === "start" || !form.from || anyRunning || !!estErr}>
          {anyRunning ? "Ett test körs redan" : busy === "start" ? "Startar…" : "Starta blindtest"}
        </button>
      </div>

      {runs.length > 0 && (
        <>
          <h3 className="ag-h">Tester</h3>
          <div className="chips">
            {runs.map((x) => (
              <button key={x.id} type="button" className="chip" aria-pressed={open?.id === x.id} onClick={() => loadRun(x.id)}>
                #{x.id} · {x.params.date_from}{x.params.date_to ? ` – ${x.params.date_to}` : ""} · {STATUS[x.status]}
              </button>
            ))}
          </div>
        </>
      )}

      {open && (
        <div className="ag-bt">
          {open.status === "running" && <TestProgress run={open} onChanged={() => { loadRun(open.id); loadRuns(); }} />}
          {open.status === "error" && <ul className="ag-warn"><li>Testet misslyckades: {res?.error ?? "okänt fel"}</li></ul>}
          {res && res.train && (
            <>
              <div className="small muted">
                {day(res.period.from)} – {day(res.period.to)} · gräns {res.period.split ? day(res.period.split) : "–"} · {res.blind ? "blint" : "inte blint"} · anrop {res.calls.train} + {res.calls.test} ·
                beslut: {Object.entries(res.decisions).filter(([, n]) => n).map(([k, n]) => `${({ buy: "köp", sell: "sälj", close: "stäng", move_sl: "flytta SL", hold: "avvakta", unreadable: "oläsbara", failed: "misslyckade", screened: "förgranskade bort", pending: "väntande entry", filled: "fyllda", expired: "utgångna" } as Record<string, string>)[k] ?? k} ${n}`).join(", ")}
                {open.status === "cancelled" && " · avbrutet – resultatet gäller bara delen som hann köras"}
              </div>
              {res.warnings.length > 0 && <ul className="ag-warn">{res.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
              <Stats label="Testdel (fryst – det som räknas)" s={res.test} help={HELP.split} />
              <Stats label="Inlärningsdel" s={res.train} />
              {res.principles.length > 0 && (
                <div className="ailab-principles">
                  <h3 className="ag-h">Principer den lärde sig</h3>
                  <ol>{res.principles.map((x) => <li key={x}>{x}</li>)}</ol>
                  {open.status === "done" && (
                    <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                      <button className="btn btn-sm btn-primary" onClick={() => act(() => bridge(`ai-tests/${open.id}/adopt`, { method: "POST", body: JSON.stringify({ principles: true, lessons: false }) }), "Principerna ligger nu i kunskapsbanken")}>
                        Lägg i kunskapsbanken
                      </button>
                      <button className="btn btn-sm" onClick={() => act(() => bridge(`ai-tests/${open.id}/adopt`, { method: "POST", body: JSON.stringify({ principles: false, lessons: true }) }), "Testets lärdomar används nu")}>
                        Använd även de enskilda lärdomarna
                      </button>
                    </div>
                  )}
                </div>
              )}
              {(res.feed?.length ?? 0) > 0 && (
                <>
                  <h3 className="ag-h">Beslut och affärer</h3>
                  <Feed items={testFeed(res.feed)} height={220} />
                </>
              )}
              {res.trades.length > 0 && (
                <div className="table-wrap">
                  <table className="ptable">
                    <thead><tr><th>Del</th><th>In</th><th>Typ</th><th>Resultat</th><th>Ut</th><th>Motivering</th></tr></thead>
                    <tbody>
                      {res.trades.slice(0, 80).map((x, i) => (
                        <tr key={i} title={x.lesson ? `Lärdom: ${x.lesson}` : x.analysis}>
                          <td>{x.phase === "train" ? "Inlärning" : "Test"}</td>
                          <td>{fmtTime(x.time)}</td>
                          <td><span className={`badge ${x.side === "buy" ? "badge-buy" : "badge-sell"}`}>{x.side === "buy" ? "Köp" : "Sälj"}</span></td>
                          <td className={`num strong ${tone(x.r)}`}>{r(x.r)}</td>
                          <td>{x.exit_reason}</td>
                          <td className="ailab-why">{x.reason}{x.lesson && <div className="small muted">Lärdom: {x.lesson}</div>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </div>
      )}

      <h3 className="ag-h">Lärdomar</h3>
      <p className="small muted">Skrivs efter varje stängd affär (live och i blindtest). Aktiva lärdomar följer med i AI:ns beslut – de senaste {ai?.lessons_in_prompt ?? 12}.</p>
      {lessons.length === 0 && <div className="empty">Inga lärdomar än</div>}
      <div className="ailab-lessons">
        {lessons.map((l) => (
          <div key={l.id} className={`ailab-lesson ${l.active ? "" : "off"}`}>
            <div className="ailab-lesson-head small muted">
              <span>{l.source === "live" ? "Live" : `Blindtest #${l.run_id}`}</span>
              {l.result_r != null && <span className={tone(l.result_r)}>{r(l.result_r)}</span>}
              {l.verdict && <span>{l.verdict}</span>}
              {l.tags.map((t) => <span key={t} className="ailab-tag">{t}</span>)}
              <span className="spacer" />
              <Toggle on={l.active} onChange={(v) => act(() => bridge(`lessons/${l.id}`, { method: "PATCH", body: JSON.stringify({ active: v }) }))} label="Används" />
              <button className="icon-btn" title="Ta bort lärdomen" aria-label="Ta bort lärdomen" onClick={() => act(() => bridge(`lessons/${l.id}`, { method: "DELETE" }))}><IconTrash /></button>
            </div>
            <div>{l.lesson}</div>
          </div>
        ))}
      </div>
    </section>
  );
}
