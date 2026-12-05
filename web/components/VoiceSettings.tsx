"use client";
import { Select } from "./Select";
import { useEffect, useState, type ReactNode } from "react";
import { bridge } from "@/lib/api";
import { bestBrowserVoice, chooseDeviceVoice, chosenDeviceVoice, deviceVoices, isNaturalVoice, primeAudio, resetVoiceEngine, sayWithDevice, testServerVoice } from "@/lib/speech";
import { Help } from "./Help";
import { Toggle } from "./Toggle";
import { realtimeInfo, type RTInfo } from "@/lib/realtime";
import { useToast } from "./Toast";

type Engine = { id: string; label: string; available: boolean; voices: { id: string; label: string }[]; needs: string | null };
type Opts = { engines: Engine[]; settings: { engine: string; voice: string; rate: number } };

const RT_VOICES: Record<string, string> = { marin: "Marin", cedar: "Cedar", alloy: "Alloy", ash: "Ash", ballad: "Ballad", coral: "Coral", echo: "Echo", sage: "Sage", shimmer: "Shimmer", verse: "Verse" };

/** ChatGPT realtime voice (OpenAI Realtime API): natural voice, ~0.5 s answers, interrupt by talking. */
function RealtimeSettings({ onActive }: { onActive: (active: boolean) => void }) {
  const toast = useToast();
  const [i, setI] = useState<RTInfo | null>(null);
  useEffect(() => {
    realtimeInfo(true).then(setI);
  }, []);
  useEffect(() => {
    if (i) onActive(i.available && i.settings.enabled);
  }, [i, onActive]);
  if (!i) return <div className="empty">Laddar…</div>;
  const save = async (patch: Partial<RTInfo["settings"]>) => {
    try {
      const settings = await bridge<RTInfo["settings"]>("ai/realtime", { method: "PUT", body: JSON.stringify(patch) });
      setI({ ...i, settings });
      realtimeInfo(true);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  return (
    <>
      <div className="set-row">
        <div>
          <div className="set-label lbl-help">
            Realtidsröst (ChatGPT)
            <Help>
              Samma teknik som ChatGPT:s röstläge: AI:n hör dig direkt och svarar med naturlig röst på ungefär en halv sekund,
              och du kan avbryta genom att prata. Använder samma verktyg och regler som chatten. Kräver en API-nyckel från
              platform.openai.com (OPENAI_API_KEY i serverns .env) och kostar per minut samtal – ingår inte i ChatGPT-prenumerationen.
            </Help>
          </div>
          <div className="small muted">
            {i.available ? `Röstbubblan använder realtid (${i.model}).` : "Inte tillgänglig: lägg OPENAI_API_KEY i serverns .env och starta om bryggan."}
          </div>
        </div>
        <Toggle on={i.available && i.settings.enabled} onChange={(v) => i.available && save({ enabled: v })} label="Realtidsröst" />
      </div>
      {i.available && i.settings.enabled && (
        <div className="set-row">
          <div>
            <div className="set-label">Röst i realtid</div>
            <div className="small muted">Marin och Cedar är de mest naturliga.</div>
          </div>
          <Select className="input set-input" value={i.settings.voice} onChange={(e) => save({ voice: e.target.value })} aria-label="Röst i realtid">
            {i.voices.map((v) => <option key={v} value={v}>{RT_VOICES[v] ?? v}</option>)}
          </Select>
        </div>
      )}
    </>
  );
}

/** The device's own voices: free, instant and – with a Premium/Enhanced voice – natural. */
function DeviceVoice({ primary }: { primary: boolean }) {
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [pick, setPick] = useState("");
  useEffect(() => {
    const load = () => setVoices(deviceVoices());
    load();
    setPick(chosenDeviceVoice());
    window.speechSynthesis?.addEventListener?.("voiceschanged", load);
    return () => window.speechSynthesis?.removeEventListener?.("voiceschanged", load);
  }, []);
  const current = bestBrowserVoice();
  const natural = voices.some(isNaturalVoice);
  const isApple = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.userAgent);
  return (
    <>
      <div className="set-row">
        <div>
          <div className="set-label lbl-help">
            Enhetens röst
            <Help>
              Läses upp direkt på telefonen eller datorn – gratis och utan väntan.{" "}
              {primary ? "Används nu." : "Används när serverns röst inte fungerar."} Välj en röst märkt ”naturlig” för bäst ljud.
            </Help>
          </div>
          <div className="small muted">
            {current ? `${current.name}${isNaturalVoice(current) ? " · naturlig" : ""}` : "Ingen svensk röst hittades på enheten."}
          </div>
        </div>
        <div className="row vs-voice">
          <Select className="input set-input" value={pick} onChange={(e) => { setPick(e.target.value); chooseDeviceVoice(e.target.value); }} aria-label="Enhetens röst">
            <option value="">Automatiskt (bästa)</option>
            {voices.map((v) => (
              <option key={v.voiceURI} value={v.voiceURI}>{v.name}{isNaturalVoice(v) ? " · naturlig" : v.localService ? "" : " · nätverk"}</option>
            ))}
          </Select>
          <button className="btn btn-sm" onClick={() => { primeAudio(); sayWithDevice("Hej! Så här låter jag när vi pratar om dina trades."); }}>Lyssna</button>
        </div>
      </div>
      {!natural && (
        <div className="notice vs-tip">
          <strong>Få en mycket naturligare röst gratis:</strong>{" "}
          {isApple ? (
            <>
              på Mac: <em>Systeminställningar → Hjälpmedel → Uppläst innehåll → Systemröst → Hantera röster → Svenska</em> och ladda ner
              {" "}<strong>Alva (Premium)</strong> eller <strong>Klara (Premium)</strong>. På iPhone: <em>Inställningar → Hjälpmedel → Uppläst innehåll →
              Röster → Svenska</em>. Starta sedan om webbläsaren och välj rösten här.
            </>
          ) : (
            <>ladda ner en svensk röst i operativsystemets talinställningar (i Windows: Inställningar → Tid och språk → Tal), starta om webbläsaren och välj den här.</>
          )}
        </div>
      )}
    </>
  );
}

export function VoiceSettings({ classicAI }: { classicAI?: ReactNode }) {
  const toast = useToast();
  const [rtActive, setRtActive] = useState<boolean | null>(null);
  const [o, setO] = useState<Opts | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  type Step = { step: string; ok: boolean; ms: number; detail: string };
  const [diag, setDiag] = useState<Step[] | "running" | null>(null);
  const diagnose = async () => {
    setDiag("running");
    try {
      setDiag((await bridge<{ steps: Step[] }>("tts/diagnose")).steps);
    } catch (e) {
      setDiag([{ step: "Felsökning", ok: false, ms: 0, detail: (e as Error).message }]);
    }
  };
  useEffect(() => {
    bridge<Opts>("tts/options").then(setO).catch(() => {});
  }, []);
  if (!o) return <div className="empty">Laddar…</div>;
  const eng = o.engines.find((e) => e.id === o.settings.engine) ?? o.engines[0];

  const save = async (patch: Partial<Opts["settings"]>) => {
    try {
      const settings = await bridge<Opts["settings"]>("tts/settings", { method: "PUT", body: JSON.stringify({ ...o.settings, ...patch }) });
      setO({ ...o, settings });
      resetVoiceEngine();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  const test = async () => {
    primeAudio();
    setResult("Testar…");
    setFailed(false);
    const line = "Hej! Så här låter jag när vi pratar om dina trades.";
    const r = await testServerVoice(line);
    if (r.engine === "browser") {
      const v = bestBrowserVoice();
      setResult(`Enhetens röst används${v ? ` (${v.name})` : ""}.`);
      sayWithDevice(line);
    } else {
      setFailed(!r.ok);
      setResult(r.ok ? `Serverrösten svarade på ${r.ms} ms.` : `Serverrösten fungerar inte (${r.ms} ms): ${r.error} Appen använder enhetens röst direkt i stället, utan att vänta.`);
    }
  };

  return (
    <>
      <section className="jcard">
        <h2>Röstsamtal</h2>
        <p className="small muted set-lead">Prata med AI:n via röstbubblan nere till höger – på alla sidor.</p>
        <RealtimeSettings onActive={setRtActive} />
      </section>

      {rtActive === false && (
      <section className="jcard">
        <h2>Klassisk röst</h2>
        <p className="small muted set-lead">
          Används när realtidsrösten är avstängd: din röst blir text, AI:n svarar i text som läses upp.
        </p>
        {classicAI}
        <h3 className="set-sub">Uppläsning</h3>
      <div className="set-row">
        <div>
          <div className="set-label">Röstmotor</div>
          <div className="small muted">
            {eng.needs && !eng.available ? `Kräver ${eng.needs} i serverns .env.` : eng.id === "edge" ? "Naturliga neurala röster, gratis utan nyckel – kräver att servern når Microsofts tjänst." : eng.id === "browser" ? "Enhetens inbyggda röst – svarar direkt. I Chrome används Googles svenska röst." : "Använder din API-nyckel på servern."}
          </div>
        </div>
        <Select className="input set-input" value={o.settings.engine} onChange={(e) => {
          const next = o.engines.find((x) => x.id === e.target.value)!;
          save({ engine: next.id, voice: next.voices[0]?.id ?? "" });
        }}>
          {o.engines.map((e) => (
            <option key={e.id} value={e.id} disabled={!e.available}>{e.label}{e.available ? "" : " (nyckel saknas)"}</option>
          ))}
        </Select>
      </div>
      {eng.id !== "browser" && (
        <div className="set-row">
          <div>
            <div className="set-label">Röst</div>
            <div className="small muted">Talhastighet {o.settings.rate.toFixed(2).replace(".", ",")}×</div>
          </div>
          <div className="row vs-voice">
            <Select className="input set-input" value={o.settings.voice} onChange={(e) => save({ voice: e.target.value })}>
              {eng.voices.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
            </Select>
            <input type="range" min={0.8} max={1.3} step={0.05} value={o.settings.rate} aria-label="Talhastighet"
              onChange={(e) => setO({ ...o, settings: { ...o.settings, rate: Number(e.target.value) } })}
              onPointerUp={(e) => save({ rate: Number((e.target as HTMLInputElement).value) })} />
          </div>
        </div>
      )}
      <DeviceVoice primary={eng.id === "browser" || !!result?.includes("fungerar inte")} />
      <div className="set-row">
        <div>
          <div className="set-label">Provlyssna</div>
          <div className={`small ${result?.includes("fungerar inte") ? "neg" : "muted"}`}>{result ?? "Fungerar inte serverrösten används enhetens röst i stället."}</div>
        </div>
        <button className="btn btn-sm" onClick={test}>Testa rösten</button>
      </div>
      {(failed || diag) && o.settings.engine === "edge" && (
        <div className="set-row vs-diag">
          <div>
            <div className="set-label">Felsök Microsoft-rösten</div>
            {diag === "running" && <div className="small muted">Testar serverns anslutning…</div>}
            {Array.isArray(diag) && (
              <ul className="vs-steps">
                {diag.map((d) => (
                  <li key={d.step} className={d.ok ? "ok" : "bad"}>
                    <span>{d.ok ? "✓" : "✕"} {d.step}</span>
                    <span className="small muted">{d.ms} ms – {d.detail}</span>
                  </li>
                ))}
              </ul>
            )}
            {!diag && <div className="small muted">Testar steg för steg var serverns anslutning till Microsoft stannar.</div>}
          </div>
          <button className="btn btn-sm" onClick={diagnose} disabled={diag === "running"}>Felsök</button>
        </div>
      )}
      {failed && (
        <div className="set-row">
          <div>
            <div className="set-label">Byt röst</div>
            <div className="small muted">
              Enhetens röst svarar direkt. Vill du ha ChatGPT-rösterna: lägg <code>OPENAI_API_KEY</code> i serverns .env
              (en API-nyckel från platform.openai.com – ingår inte i ChatGPT-prenumerationen, kostar ören per svar).
            </div>
          </div>
          <button className="btn btn-sm" onClick={() => { setFailed(false); setResult(null); save({ engine: "browser", voice: "" }); }}>Använd enhetens röst</button>
        </div>
      )}
      </section>
      )}
    </>
  );
}
