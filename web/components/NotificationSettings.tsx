"use client";
import { useCallback, useEffect, useState } from "react";
import { bridge } from "@/lib/api";
import { IconTrash } from "./Icons";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";

type Config = {
  public_key: string;
  settings: Record<string, boolean>;
  categories: { key: string; label: string }[];
  devices: { endpoint: string; label: string | null; created_at: number }[];
};
type DeviceState = "checking" | "unsupported" | "ios-install" | "denied" | "off" | "on";

const toKey = (b64: string) => {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
};

function deviceLabel(): string {
  const ua = navigator.userAgent;
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
    ? "iPad" : /Android/.test(ua) ? "Android" : /Mac/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : "Dator";
  const br = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : "";
  const app = window.matchMedia("(display-mode: standalone)").matches ? " (app)" : br ? ` · ${br}` : "";
  return `${os}${app}`;
}

const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const standalone = () => window.matchMedia("(display-mode: standalone)").matches || (navigator as unknown as { standalone?: boolean }).standalone === true;

export function NotificationSettings() {
  const toast = useToast();
  const [cfg, setCfg] = useState<Config | null>(null);
  const [dev, setDev] = useState<DeviceState>("checking");
  const [mine, setMine] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const c = await bridge<Config>("notify/config");
      setCfg(c);
      if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
        setDev(isIOS() && !standalone() ? "ios-install" : "unsupported");
        return;
      }
      if (Notification.permission === "denied") return setDev("denied");
      const reg = await navigator.serviceWorker.getRegistration();
      const sub = await reg?.pushManager.getSubscription();
      const on = !!sub && c.devices.some((d) => d.endpoint === sub.endpoint);
      setMine(sub?.endpoint ?? null);
      setDev(on ? "on" : "off");
    } catch (e) {
      toast((e as Error).message, true);
    }
  }, [toast]);
  useEffect(() => {
    load();
  }, [load]);

  const enable = async () => {
    if (!cfg) return;
    setBusy(true);
    try {
      const perm = await Notification.requestPermission(); // must run inside the tap (iOS)
      if (perm !== "granted") {
        setDev(perm === "denied" ? "denied" : "off");
        return;
      }
      const reg = (await navigator.serviceWorker.getRegistration()) ?? (await navigator.serviceWorker.register("/sw.js"));
      await navigator.serviceWorker.ready;
      const old = await reg.pushManager.getSubscription();
      const sub = old ?? (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: toKey(cfg.public_key) }));
      const j = sub.toJSON() as { endpoint: string; keys: Record<string, string> };
      await bridge("notify/subscribe", { method: "POST", body: JSON.stringify({ endpoint: j.endpoint, keys: j.keys, label: deviceLabel() }) });
      toast("Notiser är på för den här enheten");
      await load();
    } catch (e) {
      toast(`Kunde inte aktivera notiser: ${(e as Error).message}`, true);
    } finally {
      setBusy(false);
    }
  };

  const remove = async (endpoint: string) => {
    try {
      await bridge("notify/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint }) });
      if (endpoint === mine) {
        const reg = await navigator.serviceWorker.getRegistration();
        await (await reg?.pushManager.getSubscription())?.unsubscribe();
      }
      await load();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const test = async () => {
    try {
      const r = await bridge<{ sent: number }>("notify/test", { method: "POST" });
      toast(`Testnotis skickad till ${r.sent} ${r.sent === 1 ? "enhet" : "enheter"}`);
      load();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const setCat = async (key: string, v: boolean) => {
    try {
      const settings = await bridge<Record<string, boolean>>("notify/settings", { method: "PUT", body: JSON.stringify({ [key]: v }) });
      setCfg((c) => (c ? { ...c, settings } : c));
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  if (!cfg) return <div className="empty">Laddar…</div>;
  return (
    <>
      <div className="set-row">
        <div>
          <div className="set-label">Den här enheten</div>
          <div className="small muted">
            {dev === "checking" && "Kontrollerar…"}
            {dev === "on" && "Notiser är på. De kommer även när appen är stängd."}
            {dev === "off" && "Få en notis direkt när något viktigt händer på kontot – även när appen är stängd."}
            {dev === "denied" && "Notiser är blockerade för sidan. Tillåt dem i webbläsarens eller telefonens inställningar och ladda om."}
            {dev === "ios-install" && <>På iPhone fungerar notiser bara i den installerade appen: Safari → <strong>Dela</strong> → <strong>Lägg till på hemskärmen</strong>, öppna appen därifrån och aktivera här.</>}
            {dev === "unsupported" && "Den här webbläsaren saknar push-notiser."}
          </div>
        </div>
        {dev === "off" && <button className="btn btn-primary btn-sm" onClick={enable} disabled={busy}>{busy ? "Aktiverar…" : "Aktivera"}</button>}
        {dev === "on" && <span className="badge badge-buy">På</span>}
      </div>

      <div className="set-row">
        <div>
          <div className="set-label">Skicka notis vid</div>
          <div className="small muted">Gäller alla enheter. Reglernas lås och SL/TP-träffar kommer alltid från servern, oavsett vad appen gör.</div>
        </div>
        <button className="btn btn-sm" onClick={test} disabled={cfg.devices.length === 0}>Skicka testnotis</button>
      </div>
      <div className="nt-cats">
        {cfg.categories.map((c) => (
          <label key={c.key} className="nt-cat">
            <span>{c.label}</span>
            <Toggle on={!!cfg.settings[c.key]} onChange={(v) => setCat(c.key, v)} label={c.label} />
          </label>
        ))}
      </div>

      {cfg.devices.length > 0 && (
        <>
          <div className="set-label nt-devh">Enheter som får notiser</div>
          <div className="nt-devs">
            {cfg.devices.map((d) => (
              <div key={d.endpoint} className="nt-dev">
                <span>{d.label ?? "Okänd enhet"}{d.endpoint === mine && <span className="muted"> · den här</span>}</span>
                <span className="small muted">sedan {new Date(d.created_at * 1000).toLocaleDateString("sv-SE")}</span>
                <span className="spacer" />
                <button className="icon-btn" title="Sluta skicka notiser hit" aria-label="Ta bort enhet" onClick={() => remove(d.endpoint)}>
                  <IconTrash />
                </button>
              </div>
            ))}
          </div>
        </>
      )}
    </>
  );
}
