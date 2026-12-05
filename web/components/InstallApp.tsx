"use client";
import { useEffect, useState } from "react";

type Mode = "installed" | "prompt" | "ios" | "other";

function detect(): Mode {
  const standalone = window.matchMedia("(display-mode: standalone)").matches ||
    (navigator as unknown as { standalone?: boolean }).standalone === true;
  if (standalone) return "installed";
  if (window.__installPrompt) return "prompt";
  if (/iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) return "ios";
  return "other";
}

export function InstallApp() {
  const [mode, setMode] = useState<Mode | null>(null);
  useEffect(() => {
    const upd = () => setMode(detect());
    upd();
    window.addEventListener("installable", upd);
    return () => window.removeEventListener("installable", upd);
  }, []);
  if (!mode) return null;

  const install = async () => {
    const p = window.__installPrompt;
    if (!p) return;
    await p.prompt();
    await p.userChoice.catch(() => null);
    window.__installPrompt = null;
    setMode(detect());
  };

  return (
    <div className="set-row">
      <div>
        <div className="set-label">Installera som app</div>
        <div className="small muted">
          {mode === "installed" && "Du kör redan appen installerad."}
          {mode === "prompt" && "Lägg appen i dockan/startmenyn eller på hemskärmen – den öppnas i ett eget fönster."}
          {mode === "ios" && <>I Safari: tryck på <strong>Dela</strong> och välj <strong>Lägg till på hemskärmen</strong>.</>}
          {mode === "other" && (
            <>
              iPhone: Safari → Dela → Lägg till på hemskärmen. Android: Chrome-menyn → Installera app. Dator: Chrome/Edge →
              installera-ikonen i adressfältet. Mac Safari: Arkiv → Lägg till i Dock.
            </>
          )}
        </div>
      </div>
      {mode === "prompt" && <button className="btn btn-primary btn-sm" onClick={install}>Installera</button>}
      {mode === "installed" && <span className="badge badge-demo">Installerad</span>}
    </div>
  );
}
