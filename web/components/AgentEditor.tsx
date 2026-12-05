"use client";
import { useEffect, useState } from "react";
import { bridge } from "@/lib/api";
import { num } from "@/lib/format";
import type { Agent, AgentConfig, AIProviderId, AIProviderStatus, SavedAccount, Strategy, StrategyConfig } from "@/lib/types";
import { Help } from "./Help";
import { Segmented } from "./Segmented";
import { Select } from "./Select";
import { useToast } from "./Toast";

// Create or edit an agent, step by step like the strategy wizard: who it trades for (account), what it follows
// (strategy), its own limits and its AI. The agent trades by these limits (checked on the server for every order);
// the .env rules are for manual trading.

type Accounts = { current: number; accounts: SavedAccount[] };
type Form = {
  name: string;
  login: number;
  strategy_id: number;
  max_lot: string;
  max_positions: string;
  max_daily_loss: string;
  max_total_loss: string;
  provider: AIProviderId;
  model: string;
};

const STEPS = ["Konto", "Strategi", "Gränser", "AI", "Klart"] as const;

const HELP = {
  name: "Bara för dig – syns i listan, i händelser och i notiser.",
  maxLot: "Största lot agenten får använda (tomt = 0,10). Strategins lot eller risk räknas ut som vanligt men blir aldrig större än detta.",
  maxPositions: "Hur många positioner (och väntande ordrar) agenten får ha öppna samtidigt. Bara agentens egna räknas.",
  maxDaily: "Agentens egen dagliga förlustgräns i USD. Risken vid SL i varje ny affär måste rymmas i det som är kvar. Nås gränsen handlar agenten inte mer idag; öppna positioner ligger kvar med sin SL/TP. Tomt = ingen gräns.",
  maxTotal: "Räknat sedan agenten skapades. Nås gränsen stänger agenten av sig själv och du får en notis – ett tak för hur mycket strategin får kosta.",
  ai: "Används bara om strategin har AI-filter eller är AI-styrd. Anropen går via din prenumeration.",
};

const money = (n?: number | null) => (n == null ? "–" : `${n.toLocaleString("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} US$`);

export function AgentEditor({ agent, accounts, strategies, summarize, onDone, onNewStrategy }: {
  agent: Agent | null;
  accounts: Accounts;
  strategies: Strategy[];
  summarize: (s: StrategyConfig) => string;
  onDone: (saved: boolean) => void;
  onNewStrategy: () => void;
}) {
  const toast = useToast();
  const [ai, setAi] = useState<AIProviderStatus[]>([]);
  const [step, setStep] = useState(0);
  const c = agent?.config ?? {};
  const [f, setF] = useState<Form>({
    name: agent?.name ?? "",
    login: agent?.login ?? accounts.current,
    strategy_id: agent?.strategy_id ?? strategies[0]?.id ?? 0,
    max_lot: c.limits?.max_lot != null ? String(c.limits.max_lot) : "",
    max_positions: String(c.limits?.max_positions ?? agent?.strategy?.filters.max_positions ?? 1),
    max_daily_loss: c.limits?.max_daily_loss != null ? String(c.limits.max_daily_loss) : "",
    max_total_loss: c.limits?.max_total_loss != null ? String(c.limits.max_total_loss) : "",
    provider: c.ai?.provider ?? "claude",
    model: c.ai?.model ?? "",
  });
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    bridge<{ providers: AIProviderStatus[] }>("ai/status").then((s) => setAi(s.providers)).catch(() => {});
  }, []);
  // a strategy created from here (the newest) becomes the agent's
  const [known, setKnown] = useState(() => strategies.map((s) => s.id));
  useEffect(() => {
    const added = strategies.find((s) => !known.includes(s.id));
    if (added) setF((x) => ({ ...x, strategy_id: added.id }));
    setKnown(strategies.map((s) => s.id));
  }, [strategies]); // eslint-disable-line react-hooks/exhaustive-deps

  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const n = (v: string) => (v.trim() === "" ? null : Number(v.replace(",", ".")));
  const strategy = strategies.find((s) => s.id === f.strategy_id);
  const account = accounts.accounts.find((a) => a.login === f.login);
  const models = ai.find((p) => p.id === f.provider)?.models ?? [];
  const modelLabel = models.find((m) => m.id === f.model)?.label ?? (f.model || "standardmodell");
  const usesAI = !!strategy && (strategy.config.template === "ai" || strategy.config.ai_filter?.enabled);
  const last = STEPS.length - 1;
  const canNext = step !== 1 || !!strategy;

  const save = async () => {
    if (!strategy) return toast("Välj eller skapa en strategi först.", true);
    const config: AgentConfig = {
      limits: { max_lot: n(f.max_lot), max_positions: n(f.max_positions), max_daily_loss: n(f.max_daily_loss), max_total_loss: n(f.max_total_loss) },
      ai: { provider: f.provider, model: f.model },
    };
    setBusy(true);
    try {
      const body = { name: f.name.trim() || null, login: f.login, strategy_id: f.strategy_id, config };
      if (agent) await bridge(`agents/${agent.id}`, { method: "PATCH", body: JSON.stringify(body) });
      else await bridge("agents", { method: "POST", body: JSON.stringify(body) });
      toast(agent ? "Agenten sparad" : "Agent skapad – slå på den när du är redo");
      onDone(true);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };

  const field = (label: string, help: string | null, input: React.ReactNode, hint?: string) => (
    <div className="field">
      <label className="lbl-help">{label}{help && <Help>{help}</Help>}</label>
      {input}
      {hint && <span className="small muted">{hint}</span>}
    </div>
  );

  return (
    <section className="jcard ag-editor">
      <div className="jcard-head" style={{ padding: 0, marginBottom: 12 }}>
        <h2>{agent ? `Redigera ${agent.name}` : "Ny agent"}</h2>
        <button className="btn btn-sm" onClick={() => onDone(false)}>Stäng</button>
      </div>

      <ol className="wiz-steps" aria-label="Steg">
        {STEPS.map((name, i) => (
          <li key={name}>
            <button type="button" className={`wiz-step ${i === step ? "on" : ""} ${i < step ? "done" : ""}`}
              onClick={() => (i <= 1 || strategy) && setStep(i)} aria-current={i === step ? "step" : undefined}>
              <span className="wiz-n">{i < step ? "✓" : i + 1}</span>
              <span className="wiz-name">{name}</span>
            </button>
          </li>
        ))}
      </ol>

      <div className="wiz-body" key={step}>
        {step === 0 && (
          <>
            <p className="wiz-lead">Ge agenten ett namn och välj kontot den ska handla på.</p>
            {field("Namn", HELP.name,
              <input className="input" value={f.name} maxLength={60} placeholder={strategy?.name ?? "t.ex. Guld-trend demo"} onChange={(e) => set("name", e.target.value)} />)}
            <div className="wiz-tpls" role="radiogroup" aria-label="Konto">
              {accounts.accounts.map((a) => (
                <button key={a.login} type="button" role="radio" aria-checked={f.login === a.login} disabled={!!agent?.enabled && a.login !== f.login}
                  className={`wiz-tpl ${f.login === a.login ? "on" : ""}`} onClick={() => set("login", a.login)}>
                  <strong>{a.label || a.server}</strong>
                  <span className="small muted">#{a.login} · {a.server}{a.demo === false ? " · riktigt" : ""}</span>
                  <span className="small">{money(a.equity)}</span>
                </button>
              ))}
            </div>
            {agent?.enabled && <span className="small muted">Stoppa agenten för att byta konto.</span>}
          </>
        )}

        {step === 1 && (
          <>
            <p className="wiz-lead">Strategin är reglerna agenten följer: när den köper och säljer, SL/TP och handelstider. Samma strategi kan användas av flera agenter.</p>
            <div className="wiz-tpls" role="radiogroup" aria-label="Strategi">
              {strategies.map((st) => (
                <button key={st.id} type="button" role="radio" aria-checked={f.strategy_id === st.id}
                  className={`wiz-tpl ${f.strategy_id === st.id ? "on" : ""}`} onClick={() => set("strategy_id", st.id)}>
                  <strong>{st.name}</strong>
                  <span className="small muted">{summarize(st.config)}</span>
                </button>
              ))}
              <button type="button" className="wiz-tpl wiz-new" onClick={onNewStrategy}>
                <strong>+ Ny strategi</strong>
                <span className="small muted">Bygg en strategi i guiden – den kopplas till agenten när du sparat den.</span>
              </button>
            </div>
          </>
        )}

        {step === 2 && (
          <>
            <p className="wiz-lead">Agentens egna regler. De kontrolleras på servern vid varje order. Reglerna i Inställningar gäller din manuella handel, inte agenten. SL krävs alltid.</p>
            <div className="ag-grid ag-grid-4">
              {field("Max lot", HELP.maxLot,
                <input className="input" inputMode="decimal" value={f.max_lot} placeholder="0,10" onChange={(e) => set("max_lot", e.target.value)} />, "Tomt = 0,10")}
              {field("Max positioner", HELP.maxPositions,
                <input className="input" type="number" min={1} max={20} value={f.max_positions} onChange={(e) => set("max_positions", e.target.value)} />, "Samtidigt")}
              {field("Förlust per dag", HELP.maxDaily,
                <input className="input" inputMode="decimal" value={f.max_daily_loss} placeholder="Ingen" onChange={(e) => set("max_daily_loss", e.target.value)} />, "USD · stoppar för dagen")}
              {field("Förlust totalt", HELP.maxTotal,
                <input className="input" inputMode="decimal" value={f.max_total_loss} placeholder="Ingen" onChange={(e) => set("max_total_loss", e.target.value)} />, "USD · stänger av agenten")}
            </div>
            {!f.max_daily_loss.trim() && <div className="notice">Tips: sätt en förlustgräns per dag – utan den har agenten ingen gräns för hur mycket den kan förlora på en dag.</div>}
          </>
        )}

        {step === 3 && (
          <>
            <p className="wiz-lead">{usesAI ? "Strategin använder AI – välj vilken AI och modell agenten ska fråga." : "Strategin använder ingen AI just nu. Valet används om du slår på AI-filter eller väljer en AI-styrd strategi."}</p>
            <div className="ag-grid ag-grid-2">
              {field("AI", HELP.ai,
                <Segmented label="AI" value={f.provider} onChange={(v) => setF((x) => ({ ...x, provider: v, model: "" }))}
                  options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />)}
              {field("Modell", null,
                <Select className="input" value={f.model} onChange={(e) => set("model", e.target.value)} aria-label="Modell">
                  <option value="">Standardmodell</option>
                  {models.filter((m) => m.id).map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                </Select>)}
            </div>
          </>
        )}

        {step === last && (
          <>
            <p className="wiz-lead">Kontrollera agenten. Den skapas avstängd – slå på den i listan när du är redo.</p>
            <div className="wiz-summary">
              <div><span className="muted">Namn</span><strong>{f.name.trim() || strategy?.name || "–"}</strong></div>
              <div><span className="muted">Konto</span><strong>{account ? `${account.label || account.server} (#${account.login})` : f.login}</strong></div>
              <div><span className="muted">Strategi</span><strong>{strategy ? strategy.name : "–"}</strong></div>
              <div><span className="muted">Max lot · positioner</span><strong>{f.max_lot.trim() || "0,10"} lot · {f.max_positions || 1} st</strong></div>
              <div><span className="muted">Förlustgränser</span><strong>{f.max_daily_loss.trim() ? `${num(Number(f.max_daily_loss.replace(",", ".")))} US$/dag` : "ingen per dag"} · {f.max_total_loss.trim() ? `${num(Number(f.max_total_loss.replace(",", ".")))} US$ totalt` : "ingen total"}</strong></div>
              <div><span className="muted">AI</span><strong>{usesAI ? `${f.provider === "codex" ? "ChatGPT" : "Claude"} · ${modelLabel}` : "används inte av strategin"}</strong></div>
            </div>
          </>
        )}
      </div>

      <div className="row ag-actions">
        {step > 0 && <button className="btn" onClick={() => setStep(step - 1)}>Tillbaka</button>}
        <span className="spacer" />
        {step < last ? (
          <button className="btn btn-primary" disabled={!canNext} onClick={() => setStep(step + 1)}>Nästa: {STEPS[step + 1]}</button>
        ) : (
          <button className="btn btn-primary" onClick={save} disabled={busy || !strategy}>{busy ? "Sparar…" : agent ? "Spara agent" : "Skapa agent"}</button>
        )}
      </div>
    </section>
  );
}
