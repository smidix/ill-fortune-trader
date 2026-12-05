"use client";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { bridge } from "@/lib/api";
import type { SavedAccount } from "@/lib/types";
import { useSnap } from "./LiveProvider";
import { useToast } from "./Toast";
import { Select } from "./Select";
import { AccountAvatar, COLORS, ICONS, setAccountIcon, useAccountIcons } from "./AccountAvatar";

// PU Prime's MT5 servers (the account e-mail says which one); anything else under "Annan server…"
const SERVERS = ["PUPrime-Demo", "PUPrime-Live", "PUPrime-Live2", "PUPrime-Live3", "PUPrime-Live4", "PUPrime-Live5", "PUPrime-Live6"];

/** What is happening while MT5 logs in (it takes several seconds: the broker confirms the login first). */
function LoginProgress() {
  const steps = ["Loggar in hos PU Prime…", "Väntar på att MT5 bekräftar kontot…", "Hämtar kontoinformation…"];
  const [i, setI] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setI((x) => Math.min(x + 1, steps.length - 1)), 2500);
    return () => clearInterval(t);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="login-progress" role="status">
      <span className="spin-sm" />
      <span>{steps[i]}</span>
    </div>
  );
}

function AddAccountDialog({ onClose, onAdded }: { onClose: () => void; onAdded: (r: { accounts: SavedAccount[]; missing_symbols?: string[] }) => void }) {
  const toast = useToast();
  const [login, setLogin] = useState("");
  const [server, setServer] = useState("PUPrime-Demo");
  const [password, setPassword] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const r = await bridge<{ accounts: SavedAccount[]; missing_symbols?: string[] }>("accounts", {
        method: "POST",
        body: JSON.stringify({ login: Number(login), server: server.trim(), password: password || null, label: label.trim() || null }),
      });
      setPassword("");
      // check what actually happened: is it saved, and is the app (still) on it?
      const after = await bridge<{ current: number; accounts: SavedAccount[] }>("accounts").catch(() => null);
      const saved = after ? after.accounts.some((a) => a.login === Number(login)) : true;
      if (!saved) {
        setErr("Servern svarade att kontot lades till, men det finns inte bland sparade konton. Försök igen – och skicka gärna bryggans logg om det upprepas.");
        return;
      }
      if (after && after.current !== Number(login)) {
        toast(`Konto #${login} är sparat, men MT5 bytte tillbaka till #${after.current}. Byt till det i listan – händer det igen, säg till.`, true);
      } else {
        toast(`Konto #${login} är tillagt – appen visar nu det kontot`);
      }
      if (r.missing_symbols?.length) toast(`Kontot saknar ${r.missing_symbols.join(", ")} – symbolnamnen kan skilja mellan kontotyper.`, true);
      onAdded(after ?? r);
      onClose();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="sheet-backdrop" onClick={() => !busy && onClose()} />
      <form className="dialog" onSubmit={submit} role="dialog" aria-label="Lägg till konto">
        <h3>Lägg till MT5-konto</h3>
        <p className="small muted">
          Bridgen loggar in i MT5 med uppgifterna och sparar lösenordet krypterat på servern. Det skickas aldrig tillbaka till appen.
        </p>
        <fieldset disabled={busy} className="dialog-fields">
        <div className="field">
          <label>Kontonummer</label>
          <input className="input" inputMode="numeric" required value={login} onChange={(e) => setLogin(e.target.value.replace(/\D/g, ""))} />
        </div>
        <div className="field">
          <label>Server</label>
          <Select className="input" value={SERVERS.includes(server) ? server : "__other"} aria-label="Server"
            onChange={(e) => setServer(e.target.value === "__other" ? "" : e.target.value)}>
            {SERVERS.map((sv) => <option key={sv} value={sv}>{sv}</option>)}
            <option value="__other">Annan server…</option>
          </Select>
          {!SERVERS.includes(server) && (
            <input className="input" required autoFocus placeholder="Serverns namn, som i MT5" value={server} onChange={(e) => setServer(e.target.value)} style={{ marginTop: 6 }} />
          )}
        </div>
        <div className="field">
          <label>
            <span>Lösenord</span>
            <span>tomt = MT5:s sparade</span>
          </label>
          <input className="input" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </div>
        <div className="field">
          <label>Namn (valfritt)</label>
          <input className="input" placeholder="t.ex. Demo, Riktigt" maxLength={40} value={label} onChange={(e) => setLabel(e.target.value)} />
        </div>
        </fieldset>
        {err && <div className="notice notice-err">{err}</div>}
        {busy && <LoginProgress />}
        <div className="row">
          <button type="button" className="btn" onClick={onClose} disabled={busy}>Avbryt</button>
          <span className="spacer" />
          <button className="btn btn-primary" disabled={busy || !login || !server}>{busy ? "Loggar in…" : "Logga in och spara"}</button>
        </div>
      </form>
    </>
  );
}

const money = (n: number, cur?: string) =>
  `${n.toLocaleString("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${cur === "USD" || !cur ? "US$" : cur}`;

/** Name, server and password of a saved account, and removing it (not the one the app is on). */
function AccountEdit({ acct, active, onSaved, onDeleted }: { acct: SavedAccount; active: boolean; onSaved: (l: SavedAccount[]) => void; onDeleted: () => void }) {
  const toast = useToast();
  const [label, setLabel] = useState(acct.label ?? "");
  const [server, setServer] = useState(acct.server);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      const r = await bridge<{ accounts: SavedAccount[] }>(`accounts/${acct.login}`, {
        method: "PATCH",
        body: JSON.stringify({ label, server: server.trim(), password: password || null }),
      });
      toast("Kontot sparat");
      onSaved(r.accounts);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    if (!confirm(`Ta bort konto #${acct.login} från appen? (Kontot hos PU Prime påverkas inte.)`)) return;
    try {
      await bridge(`accounts/${acct.login}`, { method: "DELETE" });
      toast("Kontot borttaget");
      onDeleted();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  return (
    <div className="acct-edit-form">
      <input className="input" placeholder="Namn, t.ex. Demo eller Riktigt" maxLength={40} value={label} onChange={(e) => setLabel(e.target.value)} aria-label="Namn" />
      <Select className="input" value={SERVERS.includes(server) ? server : "__other"} aria-label="Server"
        onChange={(e) => setServer(e.target.value === "__other" ? "" : e.target.value)}>
        {SERVERS.map((sv) => <option key={sv} value={sv}>{sv}</option>)}
        <option value="__other">Annan server…</option>
      </Select>
      {!SERVERS.includes(server) && <input className="input" placeholder="Serverns namn" value={server} onChange={(e) => setServer(e.target.value)} aria-label="Server" />}
      <input className="input" type="password" autoComplete="new-password" placeholder="Nytt lösenord (tomt = behåll)" value={password} onChange={(e) => setPassword(e.target.value)} aria-label="Nytt lösenord" />
      <div className="row">
        <button className="btn btn-sm" onClick={remove} disabled={active} title={active ? "Byt till ett annat konto först" : "Ta bort kontot från appen"}>Ta bort konto</button>
        <span className="spacer" />
        <button className="btn btn-sm btn-primary" onClick={save} disabled={busy || !server.trim()}>{busy ? "Sparar…" : "Spara"}</button>
      </div>
      {active && <span className="small muted">Det aktiva kontot kan inte tas bort – byt till ett annat först.</span>}
    </div>
  );
}

export function AccountSwitcher({ collapsed }: { collapsed: boolean }) {
  const { snap, refresh } = useSnap();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [list, setList] = useState<SavedAccount[]>([]);
  const [busy, setBusy] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const icons = useAccountIcons();
  const ref = useRef<HTMLDivElement>(null);

  const load = () => bridge<{ current: number; accounts: SavedAccount[] }>("accounts").then((r) => setList(r.accounts)).catch(() => {});

  useEffect(() => {
    if (!open) return;
    load();
    // drop-down lists (server) open in a portal outside the menu: choosing in them must not close it
    const close = (e: MouseEvent) => {
      const t = e.target as Element;
      if (!ref.current?.contains(t) && !t.closest?.(".sel-pop")) setOpen(false);
    };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [open]);

  const switchTo = async (login: number) => {
    setBusy(login);
    try {
      await bridge(`accounts/${login}/switch`, { method: "POST" });
      toast(`Bytte till ${login}`);
      setOpen(false);
      await refresh();
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(null);
    }
  };

  const a = snap?.account;
  const current = list.find((x) => x.login === a?.login);
  // the account's own name in the sidebar (not just "Riktigt konto"), from the start and after every switch
  useEffect(() => { load(); }, [a?.login]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="acct" ref={ref}>
      <button className="acct-btn" onClick={() => setOpen((o) => !o)} title={a ? `${a.login} · ${a.server}` : "Konto"}>
        <AccountAvatar login={a?.login} label={current?.label || (a?.is_demo ? "Demo" : "Riktigt")} real={a ? !a.is_demo : false} />
        {!collapsed && a && (
          <span className="acct-text">
            <strong>{current?.label || (a.is_demo ? "Demo" : "Riktigt konto")}</strong>
            <span className="small muted num">#{a.login}{!a.is_demo && <span className="acct-real"> · riktigt</span>}</span>
          </span>
        )}
        {!collapsed && <span className="acct-caret">⌃</span>}
      </button>
      {open && (
        <div className="acct-menu">
          <div className="small muted" style={{ padding: "4px 8px 6px" }}>Konton</div>
          {list.map((x) => (
            <div key={x.login}>
              <div className={`acct-row ${x.login === a?.login ? "active" : ""}`}>
                <button className="acct-ava-btn" title="Byt ikon och färg" aria-label={`Byt ikon för ${x.login}`} aria-expanded={editing === x.login}
                  onClick={() => setEditing((e) => (e === x.login ? null : x.login))}>
                  <AccountAvatar login={x.login} label={x.label || x.server} real={x.demo === false || (/live|real/i.test(x.server) && !/demo/i.test(x.server))} size={24} />
                </button>
                <button className="acct-item" disabled={busy !== null || x.login === a?.login} onClick={() => switchTo(x.login)}>
                  <span className="acct-item-text">
                    <strong>{x.label || x.server}</strong>
                    <span className="small muted num">
                      {busy === x.login && <span className="spin-sm" />}#{x.login} · {busy === x.login ? "Byter konto…" : x.login === a?.login ? "Aktivt" : x.server}
                    </span>
                  </span>
                  <span className="acct-eq num" title={x.equity_at ? `Senast känd ${new Date(x.equity_at * 1000).toLocaleString("sv-SE")}` : undefined}>
                    {x.login === a?.login && a ? money(a.equity, a.currency) : x.equity != null ? money(x.equity) : "–"}
                  </span>
                </button>
              </div>
              {editing === x.login && (
                <div className="acct-pick">
                  <div className="acct-pick-icons">
                    <button className={!icons[x.login]?.icon ? "on" : ""} onClick={() => setAccountIcon(x.login, { icon: "", color: icons[x.login]?.color ?? COLORS[0] })} title="Bokstav">Aa</button>
                    {ICONS.map((ic) => (
                      <button key={ic} className={icons[x.login]?.icon === ic ? "on" : ""} onClick={() => setAccountIcon(x.login, { icon: ic, color: icons[x.login]?.color ?? COLORS[0] })}>{ic}</button>
                    ))}
                  </div>
                  <div className="acct-pick-colors">
                    {COLORS.map((c) => (
                      <button key={c} className={(icons[x.login]?.color ?? COLORS[0]) === c ? "on" : ""} style={{ background: c }} aria-label={`Färg ${c}`}
                        onClick={() => setAccountIcon(x.login, { icon: icons[x.login]?.icon ?? "", color: c })} />
                    ))}
                  </div>
                  <AccountEdit acct={x} active={x.login === a?.login} onSaved={(l) => { setList(l); setEditing(null); }}
                    onDeleted={() => { setEditing(null); load(); }} />
                </div>
              )}
            </div>
          ))}
          <button className="acct-item add" onClick={() => { setAdding(true); setOpen(false); }}>+ Lägg till konto</button>
        </div>
      )}
      {/* rendered on <body> so the sidebar can never clip or offset it */}
      {adding && createPortal(<AddAccountDialog onClose={() => setAdding(false)} onAdded={(r) => { setList(r.accounts as SavedAccount[]); load(); refresh(); setOpen(true); }} />, document.body)}
    </div>
  );
}
