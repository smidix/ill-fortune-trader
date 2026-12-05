"use client";
// Labb: a strategy goes Idé -> Testas -> Att bedöma -> Vinnare (or Arkiv). AI strategies get a blind test, rule
// strategies a backtest of the same period; each finished test gets the AI's verdict and a suggestion that can be
// tested as "v2"; winners become agents. Topplistan compares the best test of each strategy.
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { bridge } from "@/lib/api";
import { num, time as fmtTime, tone, usd } from "@/lib/format";
import type { Agent, AILesson, AIProviderId, AIProviderStatus, AITestCard, AITestRun, AITestStats, Strategy, Verdict } from "@/lib/types";
import { day, dur, r, Stats, TestProgress, testFeed, testTiming } from "./AILab";
import { Feed } from "./Feed";
import { Help } from "./Help";
import { IconPlus, IconTrash } from "./Icons";
import { Segmented } from "./Segmented";
import { Select } from "./Select";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";
import { DateField } from "./DateField";
import dynamic from "next/dynamic";

const EquityChart = dynamic(() => import("./JournalCharts").then((m) => m.EquityChart), { ssr: false, loading: () => <div className="chart-ph" /> });
import { Drawer } from "./Drawer";
import { AgentAvatar } from "./AgentAvatar";
import { Research } from "./Research";

const iso = (d: Date) => d.toISOString().slice(0, 10);
const VERDICT: Record<Verdict, string> = { "fortsätt": "Fortsätt", "justera": "Justera", "släng": "Släng", "för lite data": "För lite data" };
const MIN_TRADES = 30;
type Stage = "idea" | "testing" | "review" | "winner" | "archived";
type LabMeta = Record<string, { status?: "idea" | "review" | "winner" | "archived"; parent?: number }>;
type Est = { calls: number; minutes: number; kind?: string; screen?: boolean; parallel?: number };

function VerdictPill({ v }: { v?: Verdict | null }) {
  if (!v) return <span className="pill">Väntar på omdöme</span>;
  return <span className={`pill v-${v.replace(/ /g, "-")}`}>{VERDICT[v]}</span>;
}

const STEPS: { stage: Stage; title: string; text: string }[] = [
  { stage: "idea", title: "Idé", text: "Skriv en strategi eller be AI:n föreslå en" },
  { stage: "testing", title: "Testas", text: "AI-strategier blindtestas, regler backtestas" },
  { stage: "review", title: "Att bedöma", text: "Läs omdömet – testa förslaget, spara eller arkivera" },
  { stage: "winner", title: "Vinnare", text: "De som håller – gör dem till agenter" },
];

export function Lab({ strategies, agents, onNewStrategy, onEditStrategy, onMakeAgent, onChanged }: {
  strategies: Strategy[];
  agents: Agent[];
  onNewStrategy: () => void;
  onEditStrategy: (s: Strategy) => void;
  onMakeAgent: (strategyId: number) => void;
  onChanged: () => void;
}) {
  const toast = useToast();
  const [runs, setRuns] = useState<AITestRun[]>([]);
  const [meta, setMeta] = useState<LabMeta>({});
  const [testFor, setTestFor] = useState<number | null>(null);  // the "Testa" panel for this strategy
  const [openSid, setOpenSid] = useState<number | null>(null);  // a strategy's results
  const [openRunId, setOpenRunId] = useState<number | null>(null);
  const [open, setOpen] = useState<AITestRun | null>(null);
  const [cmp, setCmp] = useState<number[]>([]);
  const [showArchive, setShowArchive] = useState(false);
  const [tab, setTab] = useState<"dev" | "night" | "live">("dev");
  const [dragging, setDragging] = useState<number | null>(null);
  const [dragOver, setDragOver] = useState<Stage | null>(null);
  // dropping a card on a column: Testas starts a test, the others move it there
  const dropOn = (sid: number, to: Stage) => {
    const s = strategies.find((x) => x.id === sid);
    if (!s) return;
    if (to === "testing") return setTestFor(sid);
    const label = { idea: "Idé", review: "Att bedöma", winner: "Vinnare", archived: "Arkiv" }[to as "idea"];
    setStatus(sid, to as "idea" | "review" | "winner" | "archived", `${s.name} → ${label}`);
  };
  const inUse = useMemo(() => new Set(agents.map((a) => a.strategy_id)), [agents]);

  const load = useCallback(() => {
    bridge<AITestRun[]>("ai-tests?limit=100").then(setRuns).catch(() => {});
    bridge<LabMeta>("lab").then(setMeta).catch(() => {});
  }, []);
  useEffect(() => {
    load();
    const iv = setInterval(load, 4000);
    return () => clearInterval(iv);
  }, [load]);

  const act = async <T,>(fn: () => Promise<T>, ok?: string): Promise<T | undefined> => {
    try {
      const x = await fn();
      if (ok) toast(ok);
      load();
      onChanged();
      return x;
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  const setStatus = (sid: number, status: "idea" | "review" | "winner" | "archived", ok: string) =>
    act(() => bridge(`lab/${sid}`, { method: "PUT", body: JSON.stringify({ status }) }), ok);

  // tests per strategy, newest first; the best finished one decides its place on the toplist
  const byStrategy = useMemo(() => {
    const m = new Map<number, AITestRun[]>();
    for (const x of runs) if (x.strategy_id != null) m.set(x.strategy_id, [...(m.get(x.strategy_id) ?? []), x]);
    return m;
  }, [runs]);
  const latestDone = (sid: number) => (byStrategy.get(sid) ?? []).find((x) => x.status !== "running" && x.progress?.card);
  const stage = (s: Strategy): Stage => {
    const st = meta[String(s.id)]?.status;
    if (st === "archived") return "archived";
    if ((byStrategy.get(s.id) ?? []).some((x) => x.status === "running")) return "testing";
    if (st === "winner" || st === "idea" || st === "review") return st;
    return latestDone(s.id) ? "review" : "idea";
  };
  const columns = useMemo(() => {
    const c: Record<Stage, Strategy[]> = { idea: [], testing: [], review: [], winner: [], archived: [] };
    for (const s of strategies) if (!inUse.has(s.id)) c[stage(s)].push(s);
    return c;
  }, [strategies, meta, byStrategy, inUse]); // eslint-disable-line react-hooks/exhaustive-deps

  const openStrategy = (sid: number, rid?: number) => {
    setOpenSid(sid);
    setOpenRunId(rid ?? (byStrategy.get(sid) ?? [])[0]?.id ?? null);
    setTestFor(null);
  };
  const openRef = useRef<AITestRun | null>(null);
  openRef.current = open;
  useEffect(() => {
    if (!openRunId) return setOpen(null);
    let gone = false;
    const get = () => bridge<AITestRun>(`ai-tests/${openRunId}`).then((x) => !gone && setOpen(x)).catch(() => {});
    get();
    const iv = setInterval(() => {
      const o = openRef.current;
      if (!o || o.id !== openRunId || o.status === "running" || !o.result?.summary || o.result.summary.pending) get();
    }, 4000);
    return () => { gone = true; clearInterval(iv); };
  }, [openRunId]);

  // toplist: the best finished test of every strategy that isn't archived
  const top = useMemo(() => strategies.filter((s) => stage(s) !== "archived").map((s) => {
    const done = (byStrategy.get(s.id) ?? []).filter((x) => x.status !== "running" && x.progress?.card);
    const best = done.sort((a, b) => (b.progress!.card!.test?.expectancy_r ?? -99) - (a.progress!.card!.test?.expectancy_r ?? -99))[0];
    return best ? { s, run: best, c: best.progress!.card! } : null;
  }).filter(Boolean).sort((a, b) => (b!.c.test?.expectancy_r ?? -99) - (a!.c.test?.expectancy_r ?? -99)) as { s: Strategy; run: AITestRun; c: AITestCard }[],
  [strategies, byStrategy, meta]); // eslint-disable-line react-hooks/exhaustive-deps

  const sOpen = strategies.find((s) => s.id === openSid);
  const counts = { idea: columns.idea.length, testing: columns.testing.length, review: columns.review.length, winner: columns.winner.length };
  const live = strategies.filter((s) => inUse.has(s.id));
  return (
    <div className="lab">
      {testFor != null && strategies.find((s) => s.id === testFor) && (
        <TestPanel strategy={strategies.find((s) => s.id === testFor)!} onClose={() => setTestFor(null)}
          onStarted={(run) => { setTestFor(null); load(); openStrategy(run.strategy_id!, run.id); }} />
      )}

      {sOpen && (
        <StrategyDetail s={sOpen} runs={byStrategy.get(sOpen.id) ?? []} users={agents.filter((a) => a.strategy_id === sOpen.id)} open={open} openRunId={openRunId} setOpenRunId={setOpenRunId}
          stage={stage(sOpen)} parent={strategies.find((x) => x.id === meta[String(sOpen.id)]?.parent)}
          onClose={() => { setOpenSid(null); setOpenRunId(null); }}
          onTest={() => { setTestFor(sOpen.id); setOpenSid(null); setOpenRunId(null); }} onEdit={() => onEditStrategy(sOpen)} onMakeAgent={() => onMakeAgent(sOpen.id)}
          onStatus={(st, ok) => setStatus(sOpen.id, st, ok)}
          onVariant={async (rid) => {
            const run = await act(() => bridge<AITestRun>(`ai-tests/${rid}/variant`, { method: "POST" }), "Förslaget sparat som ny strategi – testet har startat");
            if (run) openStrategy(run.strategy_id!, run.id);
          }}
          onSummarize={(rid) => act(() => bridge(`ai-tests/${rid}/summarize`, { method: "POST" }))}
          onAdopt={(rid) => act(() => bridge(`ai-tests/${rid}/adopt`, { method: "POST", body: JSON.stringify({ principles: true }) }), "Det den lärde sig ligger nu i strategins kunskapsbank")}
          onChanged={load} />
      )}

      <div className="row lab-tabs">
        <Segmented label="Labb" value={tab} onChange={setTab}
          options={[{ value: "dev", label: "Hitta strategier" }, { value: "night", label: "Nattforskning" }, { value: "live", label: `I bruk${live.length ? ` (${live.length})` : ""}` }]} />
        <span className="spacer" />
        {tab === "dev" && <>
          <button className="btn btn-sm btn-primary" onClick={onNewStrategy}><IconPlus size={14} /> Ny strategi</button>
        </>}
      </div>

      {tab === "night" && <Research strategies={strategies} onChanged={() => { load(); onChanged(); }} />}

      {tab === "live" && (
        <section className="lab-live">
          {live.length === 0 && <div className="empty">Ingen strategi används av en agent än. Gör en vinnare till agent så hamnar den här.</div>}
          {live.map((s) => {
            const c = latestDone(s.id)?.progress?.card;
            const users = agents.filter((a) => a.strategy_id === s.id);
            return (
              <div key={s.id} className="lab-card lab-live-card" onClick={() => openStrategy(s.id)} role="button" tabIndex={0}>
                <strong>{s.name}</strong>
                <span className="small muted">{s.config.template === "ai" ? "AI" : "Regler"} · {s.config.symbol} {s.config.timeframe}</span>
                {users.map((a) => {
                  const tr = a.snapshot?.trades ?? [];
                  const net = tr.reduce((x, t) => x + t.net_profit, 0);
                  return (
                    <div key={a.id} className="lab-live-agent">
                      <AgentAvatar emoji={a.config?.look?.emoji} color={a.config?.look?.color} name={a.name} size={24} dim={!a.enabled} />
                      <span className="small">{a.name}</span><span className="spacer" />
                      <span className={`small num ${tone(net)}`}>{tr.length ? `${usd(net, true)} · 30 d` : "inga affärer än"}</span>
                    </div>
                  );
                })}
                <div className="lab-card-res">{c ? <><VerdictPill v={c.verdict} /><span className={`small ${tone(c.test?.expectancy_r ?? 0)}`}>{r(c.test?.expectancy_r)}</span><span className="small muted">i senaste testet</span></> : <span className="small muted">Inte testad i Labb</span>}</div>
              </div>
            );
          })}
        </section>
      )}

      {tab === "dev" && <>
      <section className="jcard lab-guide">
        <ol className="lab-steps">
          {STEPS.map((x, i) => (
            <li key={x.stage}><span className="lab-step-n">{i + 1}</span><div><strong>{x.title}{counts[x.stage as keyof typeof counts] ? ` · ${counts[x.stage as keyof typeof counts]}` : ""}</strong><span className="small muted">{x.text}</span></div></li>
          ))}
        </ol>
      </section>

      <div className="lab-board">
        {STEPS.map((col) => (
          <section key={col.stage} className={`lab-col c-${col.stage} ${dragOver === col.stage ? "drop" : ""}`}
            onDragOver={(e) => { if (dragging != null) { e.preventDefault(); setDragOver(col.stage); } }}
            onDragLeave={() => setDragOver((d) => (d === col.stage ? null : d))}
            onDrop={(e) => { e.preventDefault(); setDragOver(null); const sid = dragging; setDragging(null); if (sid != null) dropOn(sid, col.stage); }}>
            <h3>{col.title}<span className="muted"> {columns[col.stage].length || ""}</span></h3>
            {columns[col.stage].length === 0 && <div className="lab-empty small muted">{
              col.stage === "idea" ? "Nya strategier hamnar här" : col.stage === "testing" ? "Inget test körs" : col.stage === "review" ? "Klara tester hamnar här" : "Spara de bästa här"}</div>}
            {columns[col.stage].map((s) => {
              const run = (byStrategy.get(s.id) ?? [])[0];
              const c = latestDone(s.id)?.progress?.card;
              const users = agents.filter((a) => a.strategy_id === s.id).map((a) => a.name);
              const parent = strategies.find((x) => x.id === meta[String(s.id)]?.parent);
              return (
                <div key={s.id} className={`lab-card ${openSid === s.id ? "on" : ""} ${dragging === s.id ? "dragging" : ""}`} onClick={() => openStrategy(s.id)}
                  role="button" tabIndex={0} draggable={col.stage !== "testing"}
                  onDragStart={(e) => { setDragging(s.id); e.dataTransfer.effectAllowed = "move"; }} onDragEnd={() => { setDragging(null); setDragOver(null); }}>
                  <strong>{s.name}</strong>
                  <span className="small muted">{s.config.template === "ai" ? "AI" : "Regler"} · {s.config.symbol} {s.config.timeframe}{parent ? ` · från ${parent.name}` : ""}</span>
                  {col.stage === "testing" && run && (
                    <div className="lab-mini"><div className="ailab-bar"><span style={{ width: `${testTiming(run).frac * 100}%` }} /></div>
                      <span className="small muted">{Math.round(testTiming(run).frac * 100)} %{testTiming(run).leftMin ? ` · ≈ ${dur(testTiming(run).leftMin!)} kvar` : ""}</span></div>
                  )}
                  {c && col.stage !== "testing" && (
                    <div className="lab-card-res"><VerdictPill v={c.verdict} />
                      <span className={`small ${tone(c.test?.expectancy_r ?? 0)}`}>{r(c.test?.expectancy_r)}</span>
                      <span className="small muted">{c.test?.count ?? 0} affärer</span></div>
                  )}
                  {users.length > 0 && <span className="small muted">Agent: {users.join(", ")}</span>}

                </div>
              );
            })}
          </section>
        ))}
      </div>
      {dragging != null && (
        <div className={`lab-drop-archive ${dragOver === "archived" ? "drop" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setDragOver("archived"); }} onDragLeave={() => setDragOver(null)}
          onDrop={(e) => { e.preventDefault(); setDragOver(null); const sid = dragging; setDragging(null); if (sid != null) dropOn(sid, "archived"); }}>
          Släpp här för att arkivera
        </div>
      )}

      {top.length > 0 && (
        <section className="jcard">
          <div className="row"><h2 style={{ margin: 0 }}>Topplista</h2><span className="spacer" />
            <span className="small muted">{cmp.length >= 2 ? <button className="btn btn-sm" onClick={() => setCmp([])}>Rensa jämförelse</button> : "Bocka i två eller fler för att jämföra"}</span></div>
          <p className="small muted">Fylls i automatiskt: det bästa testet för varje strategi, bäst överst (resultat per affär i testdelen). Under {MIN_TRADES} affärer är det inte säkert.</p>
          <div className="lab-list">
            {top.map(({ s, run, c }, i) => (
              <div key={s.id} className="lab-row" onClick={() => openStrategy(s.id, run.id)}>
                <input type="checkbox" aria-label="Jämför" checked={cmp.includes(run.id)} onClick={(e) => e.stopPropagation()}
                  onChange={(e) => setCmp(e.target.checked ? [...cmp, run.id].slice(-4) : cmp.filter((y) => y !== run.id))} />
                <div className="lab-name"><strong>{i + 1}. {s.name}</strong><span className="small muted">{c.kind === "backtest" ? "Regler" : "AI"} · {c.symbol} {c.timeframe} · {c.period ? `${day(c.period.from)} – ${day(c.period.to)}` : ""}</span></div>
                <div className="lab-num"><span className="muted small">R/affär</span><strong className={tone(c.test?.expectancy_r ?? 0)}>{r(c.test?.expectancy_r)}</strong></div>
                <div className="lab-num"><span className="muted small">Affärer</span><strong className={(c.test?.count ?? 0) < MIN_TRADES ? "muted" : ""}>{c.test?.count ?? 0}</strong><span className="small muted">{num(c.per_week ?? 0, 1)}/vecka</span></div>
                <div className="lab-num"><span className="muted small">Netto</span><strong className={tone(c.test?.net ?? 0)}>{usd(c.test?.net ?? 0, true)}</strong></div>
                <VerdictPill v={c.verdict} />
              </div>
            ))}
          </div>
          {cmp.length >= 2 && <Compare runs={runs.filter((x) => cmp.includes(x.id))} name={(x) => strategies.find((s) => s.id === x.strategy_id)?.name ?? x.strategy_name ?? `Test ${x.id}`} />}
        </section>
      )}

      {columns.archived.length > 0 && (
        <section className="jcard">
          <button className="link-btn" onClick={() => setShowArchive(!showArchive)}>{showArchive ? "Dölj" : "Visa"} arkivet ({columns.archived.length})</button>
          <span className="small muted"> · Strategier du lagt undan. De syns inte i flödet eller topplistan – ta tillbaka dem eller radera för gott.</span>
          {showArchive && (
            <div className="lab-list">
              {columns.archived.map((s) => {
                const used = agents.some((a) => a.strategy_id === s.id);
                return (
                  <div key={s.id} className="lab-row lab-strat">
                    <div className="lab-name"><strong>{s.name}</strong><span className="small muted">{s.config.template === "ai" ? "AI" : "Regler"} · {s.config.symbol} {s.config.timeframe}</span></div>
                    <button className="btn btn-sm" onClick={() => setStatus(s.id, "idea", `${s.name} tillbaka i Labb`)}>Ta tillbaka</button>
                    <button className="icon-btn" title={used ? "Används av en agent" : "Radera för gott"} aria-label="Radera strategi" disabled={used}
                      onClick={() => confirm(`Radera ${s.name} för gott?`) && act(() => bridge(`strategies/${s.id}`, { method: "DELETE" }), `${s.name} raderad`)}><IconTrash /></button>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}
      </>}
    </div>
  );
}

// ---- "Testa": period and (for AI strategies) a few options, with the estimate ----------------------
function TestPanel({ strategy, onClose, onStarted }: { strategy: Strategy; onClose: () => void; onStarted: (r: AITestRun) => void }) {
  const toast = useToast();
  const isAI = strategy.config.template === "ai";
  const [form, setForm] = useState({ from: iso(new Date(Date.now() - (isAI ? 60 : 365) * 86400_000)), to: "", train: 0.5, model: "", blind: true, capital: "1000",
    provider: (strategy.config.ai_strategy?.provider ?? "claude") as AIProviderId });
  const [est, setEst] = useState<Est | null>(null);
  const [estErr, setEstErr] = useState("");
  const [busy, setBusy] = useState(false);
  // the AI that plays the agent in the test (the agent you make from it can use another one)
  const [providers, setProviders] = useState<AIProviderStatus[]>([]);
  useEffect(() => {
    bridge<{ providers: AIProviderStatus[] }>("ai/status").then((st) => setProviders(st.providers)).catch(() => {});
  }, []);
  const models = (providers.find((x) => x.id === form.provider)?.models ?? []).filter((m) => m.id);
  const body = () => ({ strategy_id: strategy.id, date_from: form.from, date_to: form.to || undefined, train_share: form.train,
    blind: form.blind, provider: isAI ? form.provider : undefined, model: form.model || undefined,
    capital: isAI && Number(form.capital.replace(",", ".")) > 0 ? Number(form.capital.replace(",", ".")) : undefined });
  useEffect(() => {
    let gone = false;
    setEst(null); setEstErr("");
    const tm = setTimeout(() => {
      bridge<Est>("ai-tests/estimate", { method: "POST", body: JSON.stringify(body()) })
        .then((e) => !gone && setEst(e)).catch((e) => !gone && setEstErr((e as Error).message));
    }, 400);
    return () => { gone = true; clearTimeout(tm); };
  }, [form.from, form.to]); // eslint-disable-line react-hooks/exhaustive-deps
  const start = async () => {
    setBusy(true);
    try {
      onStarted(await bridge<AITestRun>("ai-tests", { method: "POST", body: JSON.stringify(body()) }));
      toast(isAI ? "Testet har startat – det syns under Testas" : "Backtestet körs");
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Drawer title={`Testa ${strategy.name}`} subtitle={`${isAI ? "AI" : "Regler"} · ${strategy.config.symbol} ${strategy.config.timeframe}`} onClose={onClose}
      footer={<>
        <span className="small">{estErr ? <span className="neg">{estErr}</span> : !est ? <span className="muted">Räknar…</span>
          : est.kind === "backtest" ? <span className="muted">Klart på några sekunder</span>
          : <span title={`${est.screen ? "Med snabb förgranskning. " : ""}Inlärningsdelen körs i ordning, testdelen i ${est.parallel ?? 1} delar samtidigt.`}>≈ <strong>{dur(est.minutes)}</strong>{est.screen ? " · med förgranskning" : ""}</span>}</span>
        <span className="spacer" />
        <button className="btn btn-primary" onClick={start} disabled={busy || !!estErr}>{busy ? "Startar…" : "Starta test"}</button>
      </>}>
      <p className="small muted">{isAI ? "AI:n handlar perioden blint – utan att veta instrument, datum eller utfall. Första halvan lär den sig, andra halvan är det riktiga testet. Längre period = säkrare svar."
        : "Reglerna backtestas på perioden med samma regler som live. Klart på några sekunder."}</p>
      {isAI && <p className="small muted">{(strategy.config.filters.max_positions ?? 1) > 1
        ? `Upp till ${strategy.config.filters.max_positions} affärer samtidigt, var och en med egen stop loss.`
        : "En affär i taget."} Ändras under <em>Redigera strategin → När</em>.</p>}
      <div className="lab-form2">
        <div className="field"><label>Från</label><DateField value={form.from} min="2015-01-01" max={form.to || undefined} onChange={(v) => v && setForm({ ...form, from: v })} /></div>
        <div className="field"><label>Till</label><DateField value={form.to} min={form.from} clearable placeholder="Idag" onChange={(v) => setForm({ ...form, to: v })} /></div>
      </div>
      {isAI && (
          <>
          <div className="lab-form2">
            <div className="field">
              <label className="lbl-help">AI som tänker<Help>Testet körs med den här AI:n. Agenten du sedan gör av strategin kan använda en annan – men testa helst med samma som den ska använda live.</Help></label>
              <Segmented label="AI" value={form.provider} onChange={(v: AIProviderId) => setForm({ ...form, provider: v, model: "" })}
                options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
            </div>
            <div className="field">
              <label>Modell</label>
              <Select className="input" value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })}>
                <option value="">Standard</option>
                {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
              </Select>
            </div>
            <div className="field">
              <label className="lbl-help">Startkapital (USD)<Help>Pengarna AI:n handlar med i testet. Saldot följs affär för affär, varje order måste rymmas i den fria marginalen (som hos mäklaren), positioner stängs vid stop out och testet stannar om kassan tar slut. Inlärningsdelen och testdelen börjar båda med det här beloppet. Tomt = ingen kassa.</Help></label>
              <input className="input" inputMode="decimal" value={form.capital} placeholder="Ingen" onChange={(e) => setForm({ ...form, capital: e.target.value })} />
            </div>
            <div className="field">
              <label className="lbl-help">Inlärningsdel<Help>Första delen handlar och lär sig AI:n. Sedan fryses lärdomarna och resten är det riktiga testet.</Help></label>
              <Segmented label="Inlärningsdel" value={String(form.train)} onChange={(v) => setForm({ ...form, train: Number(v) })}
                options={[{ value: "0.3", label: "30 %" }, { value: "0.5", label: "50 %" }, { value: "0.7", label: "70 %" }]} />
            </div>
          </div>
          <div className="set-row">
            <div><div className="set-label lbl-help">Blint<Help>AI:n får inte veta instrument, datum eller prisnivå – den kan inte minnas hur det gick.</Help></div>
              <div className="small muted">Dölj instrument, datum och prisnivå</div></div>
            <Toggle on={form.blind} onChange={(v) => setForm({ ...form, blind: v })} label="Blint" />
          </div>
          </>
      )}
    </Drawer>
  );
}

// ---- a strategy's results: verdict, what to do next, the numbers ------------------------------------
function StrategyDetail({ s, runs, users = [], open, openRunId, setOpenRunId, stage, parent, onClose, onTest, onEdit, onMakeAgent, onStatus, onVariant, onSummarize, onAdopt, onChanged }: {
  s: Strategy; runs: AITestRun[]; users?: Agent[]; open: AITestRun | null; openRunId: number | null; setOpenRunId: (id: number) => void;
  stage: Stage; parent?: Strategy; onClose: () => void; onTest: () => void; onEdit: () => void; onMakeAgent: () => void;
  onStatus: (st: "idea" | "winner" | "archived", ok: string) => void; onVariant: (rid: number) => void;
  onSummarize: (rid: number) => void; onAdopt: (rid: number) => void; onChanged: () => void;
}) {
  const res = open?.result;
  const summ = res?.summary;
  return (
    <Drawer wide title={s.name} subtitle={`${s.config.template === "ai" ? "AI" : "Regler"} · ${s.config.symbol} ${s.config.timeframe}${parent ? ` · förslag från ${parent.name}` : ""}`}
      onClose={onClose} footer={<><button className="btn btn-sm" onClick={onEdit}>Redigera strategin</button><span className="spacer" /><button className="btn btn-sm" onClick={onTest}>Nytt test</button></>}>
    <div className="lab-detail">
      {runs.length === 0 && (
        <div className="lab-summary"><strong>Inte testad än</strong><p className="small muted">Starta ett test för att se om den håller.</p>
          <div className="row lab-actions"><button className="btn btn-sm btn-primary" onClick={onTest}>Testa</button></div></div>
      )}
      {users.length > 0 && (
        <div className="lab-users">
          <h3 className="ag-h">I bruk</h3>
          {users.map((a) => {
            const tr = a.snapshot?.trades ?? [];
            const net = tr.reduce((x, t) => x + t.net_profit, 0);
            const w = tr.filter((t) => t.net_profit > 0).length;
            return (
              <div key={a.id} className="lab-live-agent">
                <AgentAvatar emoji={a.config?.look?.emoji} color={a.config?.look?.color} name={a.name} size={26} dim={!a.enabled} />
                <span>{a.name}</span><span className="small muted">{a.enabled ? "på" : "av"}</span><span className="spacer" />
                <span className="small muted">{tr.length} affärer · {tr.length ? `${Math.round((w / tr.length) * 100)} % vinnare` : "–"}</span>
                <strong className={`num ${tone(net)}`}>{tr.length ? usd(net, true) : "–"}</strong><span className="small muted">30 d</span>
              </div>
            );
          })}
        </div>
      )}
      {runs.length > 0 && (
        <div className="lab-runs">
          <h3 className="ag-h">Tester</h3>
          {runs.map((x) => {
            const c = x.progress?.card;
            const p = x.progress;
            const part = c && !c.test?.count && c.train?.count ? c.train : c?.test;  // a stopped test: its learning part
            const stopped = x.status === "cancelled";
            const pr = !c && p?.trades ? { n: p.trades.train + p.trades.test, r: (p.r?.train ?? 0) + (p.r?.test ?? 0),
              pct: p.total ? Math.round((p.done / p.total) * 100) : 0 } : null;
            return (
              <button key={x.id} type="button" className={`lab-run ${openRunId === x.id ? "on" : ""}`} onClick={() => setOpenRunId(x.id)}>
                <span>{x.params.date_from}{x.params.date_to ? ` – ${x.params.date_to}` : " – idag"}</span>
                <span className="small muted">{c?.kind === "backtest" || x.params.kind === "backtest" ? "Backtest" : "Blindtest"}</span>
                <span className="spacer" />
                {x.status === "running" ? <span className="small muted">pågår</span> : c ? <>
                  <span className={`small ${tone(part?.expectancy_r ?? 0)}`}>{r(part?.expectancy_r)}</span>
                  <span className="small muted">{part?.count ?? 0} affärer{part === c.train && part !== c.test ? " (inlärning)" : ""}</span>
                  {stopped ? <span className="pill">Avbruten</span> : <VerdictPill v={c.verdict} />}
                </> : pr ? <>
                  <span className={`small ${tone(pr.r)}`}>{pr.r > 0 ? "+" : ""}{num(pr.r, 1)} R</span>
                  <span className="small muted">{pr.n} affärer · {pr.pct} % körd</span>
                  <span className="pill">{x.status === "error" ? "Fel" : "Avbruten"}</span>
                </> : <span className="small muted">{x.status === "error" ? "fel" : stopped ? "avbruten" : "klart"}</span>}
              </button>
            );
          })}
        </div>
      )}
      {open?.status === "running" && <TestProgress run={open} onChanged={onChanged} />}
      {open && open.status !== "running" && !res?.train && open.progress?.trades && <Stopped run={open} />}
      {open?.status === "error" && <ul className="ag-warn"><li>Testet misslyckades: {res?.error ?? "okänt fel"}</li></ul>}
      {open && open.status !== "running" && res?.train && (
        <>
          <div className={`lab-summary v-${summ?.verdict?.replace(/ /g, "-") ?? "none"}`}>
            {summ?.pending || (!summ && open.status === "done") ? <div className="muted">AI:n skriver ett omdöme…</div>
              : summ?.error || !summ ? <div className="row"><span className="muted">{summ?.error ?? "Inget omdöme än"}</span><span className="spacer" />
                <button className="btn btn-sm" onClick={() => onSummarize(open.id)}>Låt AI:n bedöma</button></div>
              : (
                <>
                  <div className="row" style={{ gap: 10 }}><VerdictPill v={summ.verdict} /><strong>{summ.headline}</strong></div>
                  <p>{summ.summary}</p>
                  {summ.few_trades_because && <p className="small muted">Få affärer: {summ.few_trades_because}</p>}
                  {!!summ.suggestions?.length && <ul className="small">{summ.suggestions.map((x) => <li key={x}>{x}</li>)}</ul>}
                </>
              )}
            <div className="row lab-actions">
              {(summ?.revised_instructions || Object.keys(summ?.changes ?? {}).length > 0) && (
                <button className="btn btn-sm btn-primary" onClick={() => onVariant(open.id)}>Testa förslaget</button>
              )}
              {stage !== "winner" && <button className="btn btn-sm" onClick={() => onStatus("winner", `${s.name} sparad som vinnare`)}>Spara som vinnare</button>}
              {stage === "winner" && <button className="btn btn-sm btn-primary" onClick={onMakeAgent}>Gör till agent</button>}
              <button className="btn btn-sm" onClick={onTest}>Testa igen</button>
              {res.principles?.length > 0 && open.status === "done" && <button className="btn btn-sm" onClick={() => onAdopt(open.id)}>Spara det den lärde sig</button>}
              <button className="btn btn-sm" onClick={() => onStatus("archived", `${s.name} arkiverad`)}>Arkivera</button>
            </div>
          </div>
          {res.warnings.length > 0 && <ul className="ag-warn">{res.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
          <div className="lab-parts">
            <PartStats title="Inlärningsdelen" sub={res.period?.split ? `${day(res.period.from)} – ${day(res.period.split)}` : "Första delen"}
              note={res.kind === "backtest" ? "Första delen av perioden" : "AI:n handlar och lär sig"} s={res.train} />
            <PartStats title="Testdelen" sub={res.period?.split ? `${day(res.period.split)} – ${day(res.period.to)}` : "Andra delen"}
              note={res.kind === "backtest" ? "Det som räknas: data den inte anpassats till" : "Det som räknas: lärdomarna frysta"} s={res.test} main />
          </div>
          {res.trades.length > 1 && <RunChart trades={res.trades} split={res.period?.split ?? null} />}
          {(res.feed?.length ?? 0) > 0 && <><h3 className="ag-h">Beslut</h3><Feed items={testFeed(res.feed)} height={200} /></>}
          {res.principles?.length > 0 && <><h3 className="ag-h">Principer den lärde sig</h3><ol className="small lab-principles">{res.principles.map((x) => <li key={x}>{x}</li>)}</ol></>}
          {res.trades.length > 0 && (
            <>
              <h3 className="ag-h">Affärer</h3>
              <div className="table-wrap">
                <table className="ptable lab-table">
                  <thead><tr><th>Del</th><th>In</th><th>Typ</th><th>Resultat</th><th>Tid</th><th>Ut</th></tr></thead>
                  {res.trades.slice(0, 100).map((x, i) => (
                    // the reason gets its own full-width row under the trade, so long texts wrap instead of
                    // pushing the table wider than the drawer
                    <tbody key={i} className="lab-trade">
                      <tr><td>{x.phase === "train" ? "Inlärning" : "Test"}</td><td>{fmtTime(x.time)}</td>
                        <td><span className={`badge ${x.side === "buy" ? "badge-buy" : "badge-sell"}`}>{x.side === "buy" ? "Köp" : "Sälj"}</span></td>
                        <td className={`num strong ${tone(x.r ?? 0)}`}>{r(x.r)}</td>
                        <td className="num">{x.exit_time <= x.time ? "samma stapel" : dur(Math.round((x.exit_time - x.time) / 60))}</td>
                        <td>{x.exit_reason}</td></tr>
                      {(x.reason || x.plan) && <tr><td colSpan={6} className="ailab-why">{x.reason}{x.plan && <div className="small muted">Plan: {[x.plan["mål"] && `mål ${x.plan["mål"]}`, x.plan.ogiltig_om && `fel om ${x.plan.ogiltig_om}`].filter(Boolean).join(" · ")}</div>}</td></tr>}
                    </tbody>
                  ))}
                </table>
              </div>
            </>
          )}

        </>
      )}
      {s.config.template === "ai" && <StrategyLessons sid={s.id} reload={open?.status} />}
    </div>
    </Drawer>
  );
}

/** The test's result over time: P/L after each trade (both parts; the frozen test part starts at the split). */
function RunChart({ trades, split }: { trades: { time: number; exit_time: number; pnl: number; side: string; phase: string }[]; split: number | null }) {
  const data = useMemo(() => {
    let eq = 0;
    return trades.slice().sort((a, b) => a.exit_time - b.exit_time).map((t) => {
      eq += t.pnl;
      return { t: t.exit_time, equity: Math.round(eq * 100) / 100, pnl: t.pnl, label: `${t.phase === "train" ? "Inlärning" : "Test"} · ${t.side === "buy" ? "köp" : "sälj"} · ${fmtTime(t.exit_time)}` };
    });
  }, [trades]);
  return (
    <div>
      <div className="small muted">Resultat över tiden (USD){split ? ` · testdelen börjar ${day(split)}` : ""}</div>
      <EquityChart data={data} />
    </div>
  );
}

/** One part of a test (learning / test) as a compact column, so the two sit side by side. */
// a test that stopped before it finished (stopped by hand or by a server restart): what it got to, from its progress
function Stopped({ run }: { run: AITestRun }) {
  const p = run.progress!;
  const part = (k: "train" | "test"): AITestStats => {
    const n = p.trades[k] ?? 0, w = p.wins?.[k] ?? 0, rr = p.r?.[k] ?? 0;
    return { count: n, wins: w, win_rate: n ? w / n : 0, net: p.net[k] ?? 0, profit_factor: null, expectancy_r: n ? rr / n : null,
      max_drawdown: 0, avg_win: 0, avg_loss: 0 };
  };
  const pct = p.total ? Math.round((p.done / p.total) * 100) : 0;
  return (
    <>
      <div className="lab-summary">
        <strong>Avbrutet vid {pct} % ({p.phase === "test" ? "testdelen" : "inlärningsdelen"})</strong>
        <p className="small muted">Testet stoppades innan det var klart – för hand eller när servern startades om vid en uppdatering. Siffrorna nedan är så långt det kom. Avbrutna tester får inget omdöme; starta ett nytt test för det.</p>
      </div>
      <div className="lab-parts">
        <PartStats title="Inlärningsdelen" sub={`${p.lessons} lärdomar`} note="Så långt det kom" s={part("train")} />
        {(p.trades.test ?? 0) > 0 && <PartStats title="Testdelen" sub="" note="Så långt det kom" s={part("test")} main />}
      </div>
      {(p.feed?.length ?? 0) > 0 && <><h3 className="ag-h">Senaste besluten</h3><Feed items={testFeed(p.feed!)} height={200} /></>}
    </>
  );
}

// everything the strategy has learnt from its trades: on/off, edit, delete (only the ones that are on reach the AI)
function StrategyLessons({ sid, reload }: { sid: number; reload?: string }) {
  const toast = useToast();
  const [list, setList] = useState<AILesson[]>([]);
  const [all, setAll] = useState(false);
  const [edit, setEdit] = useState<{ id: number; text: string } | null>(null);
  const load = useCallback(() => bridge<AILesson[]>(`strategies/${sid}/lessons?limit=500`).then(setList).catch(() => {}), [sid]);
  useEffect(() => { load(); }, [load, reload]);
  const on = list.filter((l) => l.active);
  const shown = all ? list : on;
  const patch = async (ids: number[], body: Record<string, unknown>) => {
    try {
      await Promise.all(ids.map((id) => bridge(`lessons/${id}`, { method: "PATCH", body: JSON.stringify(body) })));
      setList((xs) => xs.map((x) => (ids.includes(x.id) ? { ...x, ...body } : x)));
    } catch (e) { toast((e as Error).message, true); }
  };
  const del = async (id: number) => {
    try { await bridge(`lessons/${id}`, { method: "DELETE" }); setList((xs) => xs.filter((x) => x.id !== id)); }
    catch (e) { toast((e as Error).message, true); }
  };
  if (!list.length) return null;
  return (
    <div className="lab-lessons">
      <div className="row lab-lessons-head">
        <h3 className="ag-h lbl-help">Lärdomar<Help>Det AI:n har lärt sig av sina affärer och missade lägen. Bara de som är <strong>på</strong> skickas med i besluten – i nya tester och för agenter som kör strategin. Lärdomar från ett test är av tills du slår på dem (eller sparar testets lärdomar).</Help></h3>
        <span className="spacer" />
        <Segmented label="Visa" value={all ? "all" : "on"} onChange={(v) => setAll(v === "all")}
          options={[{ value: "on", label: `På (${on.length})` }, { value: "all", label: `Alla (${list.length})` }]} />
      </div>
      {all && <div className="row small lab-lessons-bulk">
        <button className="link-btn" onClick={() => patch(list.filter((l) => !l.active).map((l) => l.id), { active: true })}>Slå på alla</button>
        <button className="link-btn" onClick={() => patch(on.map((l) => l.id), { active: false })}>Slå av alla</button>
      </div>}
      {!shown.length && <div className="empty small">Inga lärdomar är på – visa alla och slå på dem du vill ha.</div>}
      <div className="ailab-lessons">
        {shown.map((l) => (
          <div key={l.id} className={`ailab-lesson ${l.active ? "" : "off"}`}>
            <div className="ailab-lesson-head small muted">
              {l.tags.map((tg) => <span key={tg} className="ailab-tag">{tg}</span>)}
              {l.result_r != null && <span className={tone(l.result_r)}>{r(l.result_r)}</span>}
              <span>{l.source === "test" ? `test #${l.run_id}` : "live"}</span>
              <span className="spacer" />
              <button className="icon-btn" title="Ändra" aria-label="Ändra lärdomen" onClick={() => setEdit({ id: l.id, text: l.lesson })}>✎</button>
              <button className="icon-btn" title="Ta bort" aria-label="Ta bort lärdomen" onClick={() => del(l.id)}><IconTrash /></button>
              <Toggle on={l.active} onChange={(v) => patch([l.id], { active: v })} label="Används" />
            </div>
            {edit?.id === l.id ? (
              <div className="lab-lesson-edit">
                <textarea className="input" rows={3} value={edit.text} maxLength={600} onChange={(e) => setEdit({ id: l.id, text: e.target.value })} />
                <div className="row"><span className="spacer" />
                  <button className="btn btn-sm" onClick={() => setEdit(null)}>Avbryt</button>
                  <button className="btn btn-sm btn-primary" disabled={edit.text.trim().length < 3}
                    onClick={() => patch([l.id], { lesson: edit.text.trim() }).then(() => setEdit(null))}>Spara</button>
                </div>
              </div>
            ) : <div>{l.lesson}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}

function PartStats({ title, sub, note, s, main = false }: { title: string; sub: string; note: string; s: AITestStats; main?: boolean }) {
  const row = (label: string, value: React.ReactNode, cls = "") => <div className="lab-part-row"><span className="muted">{label}</span><strong className={cls}>{value}</strong></div>;
  return (
    <div className={`lab-part ${main ? "main" : ""}`}>
      <div className="lab-part-head"><strong>{title}</strong><span className="small muted">{sub}</span></div>
      <span className="small muted">{note}</span>
      <div className={`lab-part-big ${tone(s.expectancy_r ?? 0)}`}>{s.count ? <>{r(s.expectancy_r)}<span className="small muted"> per affär</span></> : <span className="muted">Inga affärer</span>}</div>
      {row("Affärer", s.count)}
      {row("Vinnare", s.count ? `${Math.round(s.win_rate * 100)} %` : "–")}
      {row("Netto", usd(s.net, true), tone(s.net))}
      {row("Max drawdown", s.max_drawdown ? usd(-s.max_drawdown) : "–", s.max_drawdown ? "neg" : "")}
      {s.end_balance != null && row("Saldo", `${usd(s.start_balance ?? 0)} → ${usd(s.end_balance)}`, tone(s.end_balance - (s.start_balance ?? 0)))}
      {s.avg_hold_min != null && row("Tid i affär", `≈ ${dur(Math.round(s.avg_hold_min))}`)}
    </div>
  );
}

function Compare({ runs, name }: { runs: AITestRun[]; name: (x: AITestRun) => string }) {
  const rows: [string, (x: AITestRun) => React.ReactNode, ((x: AITestRun) => number) | null][] = [
    ["Omdöme", (x) => <VerdictPill v={x.progress!.card!.verdict} />, null],
    ["R per affär (test)", (x) => r(x.progress!.card!.test?.expectancy_r), (x) => x.progress!.card!.test?.expectancy_r ?? -99],
    ["Affärer (test)", (x) => `${x.progress!.card!.test?.count ?? 0} · ${num(x.progress!.card!.per_week ?? 0, 1)}/v`, (x) => x.progress!.card!.test?.count ?? 0],
    ["Vinnare", (x) => `${Math.round((x.progress!.card!.test?.win_rate ?? 0) * 100)} %`, (x) => x.progress!.card!.test?.win_rate ?? 0],
    ["Netto (test)", (x) => usd(x.progress!.card!.test?.net ?? 0, true), (x) => x.progress!.card!.test?.net ?? 0],
    ["Max drawdown", (x) => usd(-(x.progress!.card!.test?.max_drawdown ?? 0)), (x) => -(x.progress!.card!.test?.max_drawdown ?? 0)],
  ];
  const list = runs.filter((x) => x.progress?.card);
  return (
    <div className="table-wrap" style={{ marginTop: 12 }}>
      <table className="ptable lab-cmp">
        <thead><tr><th />{list.map((x) => <th key={x.id}>{name(x)}<div className="small muted">{x.progress!.card!.symbol} {x.progress!.card!.timeframe}</div></th>)}</tr></thead>
        <tbody>{rows.map(([label, cell, score]) => {
          const best = score ? Math.max(...list.map(score)) : null;
          return <tr key={label}><td className="muted">{label}</td>{list.map((x) => <td key={x.id} className={score && score(x) === best ? "lab-best" : ""}>{cell(x)}</td>)}</tr>;
        })}</tbody>
      </table>
    </div>
  );
}
