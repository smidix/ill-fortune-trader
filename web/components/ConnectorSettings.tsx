"use client";
import { useEffect, useState } from "react";
import { bridge } from "@/lib/api";
import { Help } from "./Help";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";

// Inställningar → AI → Externa assistenter: connect e.g. Grok to the app via a secret MCP URL.
type Conn = { id: string; label: string; trading: boolean; created: number; last_used: number | null; calls: number };

export function ConnectorSettings() {
  const toast = useToast();
  const [list, setList] = useState<Conn[] | null>(null);
  const [allow, setAllow] = useState(false);
  const [label, setLabel] = useState("Grok");
  const [fresh, setFresh] = useState<{ label: string; url: string } | null>(null);
  const load = () => bridge<{ connectors: Conn[]; allow_trading: boolean }>("ai/external")
    .then((r) => { setList(r.connectors); setAllow(r.allow_trading); }).catch(() => {});
  useEffect(() => { load(); }, []);

  const create = async () => {
    try {
      const r = await bridge<{ token: string; connector: Conn }>("ai/external", { method: "POST", body: JSON.stringify({ label, trading: false }) });
      setFresh({ label: r.connector.label, url: `${window.location.origin}/api/mcp/${r.token}` });
      load();
    } catch (e) { toast((e as Error).message, true); }
  };
  const patch = (c: Conn, trading: boolean) =>
    bridge(`ai/external/${c.id}`, { method: "PATCH", body: JSON.stringify({ trading }) }).then(load).catch((e) => toast((e as Error).message, true));
  const remove = (c: Conn) => {
    if (!confirm(`Ta bort kopplingen ${c.label}? Adressen slutar fungera direkt.`)) return;
    bridge(`ai/external/${c.id}`, { method: "DELETE" }).then(load).catch((e) => toast((e as Error).message, true));
  };
  const when = (ts: number | null) => ts ? new Date(ts * 1000).toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "aldrig";

  return (
    <section className="jcard">
      <h2 className="lbl-help">Externa assistenter (Grok m.fl.)<Help>
        Ger en annan AI-assistent, t.ex. Grok, tillgång till appen via en hemlig adress (MCP). Den får samma verktyg som AI:n
        här: läsa konto, priser, nyheter, journal, backtesta och hantera strategier – och handla om du tillåter det. Reglerna
        gäller alltid. Den kan inte ändra inställningar eller appens kod.
      </Help></h2>
      <p className="small muted set-lead">
        Skapa en koppling, kopiera adressen och lägg in den i Grok under <strong>Connectors → New Connector → Custom</strong>.
        Sedan kan du skriva till Grok som vanligt, t.ex. ”hur går det för mina agenter?”.
      </p>
      {fresh && (
        <div className="conn-fresh">
          <div className="set-label">Adress för {fresh.label} – visas bara nu</div>
          <div className="row">
            <input className="input" readOnly value={fresh.url} onFocus={(e) => e.currentTarget.select()} />
            <button className="btn btn-sm" onClick={() => navigator.clipboard.writeText(fresh.url).then(() => toast("Kopierad"))}>Kopiera</button>
          </div>
          <div className="small muted">Adressen är nyckeln – dela den inte. Tappar du bort den: ta bort kopplingen och skapa en ny.</div>
        </div>
      )}
      {list?.map((c) => (
        <div className="set-row" key={c.id}>
          <div>
            <div className="set-label">{c.label}</div>
            <div className="small muted">Senast använd {when(c.last_used)} · {c.calls} anrop{c.trading && !allow ? " · handel avstängd: slå på ”AI får handla” ovan" : ""}</div>
          </div>
          <div className="row">
            <Toggle on={c.trading} onChange={(v) => patch(c, v)} label="Får handla" />
            <button className="btn btn-sm" onClick={() => remove(c)}>Ta bort</button>
          </div>
        </div>
      ))}
      <div className="row conn-new">
        <input className="input" value={label} maxLength={40} onChange={(e) => setLabel(e.target.value)} placeholder="Namn, t.ex. Grok" />
        <button className="btn btn-primary btn-sm" onClick={create} disabled={!label.trim()}>Skapa koppling</button>
      </div>
    </section>
  );
}
