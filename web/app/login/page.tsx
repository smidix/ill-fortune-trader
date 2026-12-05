"use client";
import { useState } from "react";
import { LogoWordmark } from "@/components/Logo";

export default function LoginPage() {
  const [pw, setPw] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: pw }) });
    if (r.ok) {
      window.location.href = "/";
      return;
    }
    const b = await r.json().catch(() => ({}));
    setErr(b.message ?? "Kunde inte logga in");
    setBusy(false);
  };

  return (
    <div className="login-wrap">
      <form className="card login" onSubmit={submit}>
        <h1 className="login-title"><LogoWordmark height={34} title="Ill Fortune" /></h1>
        <p className="muted" style={{ margin: "0 0 20px" }}>Logga in för att fortsätta</p>
        <input className="input" type="password" autoFocus autoComplete="current-password" placeholder="Lösenord" value={pw} onChange={(e) => setPw(e.target.value)} style={{ padding: "11px 12px", marginBottom: 10 }} />
        {err && <div className="notice notice-err" style={{ marginBottom: 10 }}>{err}</div>}
        <button className="btn btn-primary btn-lg" disabled={busy || !pw}>{busy ? "Loggar in…" : "Logga in"}</button>
      </form>
    </div>
  );
}
