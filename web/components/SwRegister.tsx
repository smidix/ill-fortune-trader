"use client";
import { useEffect } from "react";

type InstallPrompt = Event & { prompt: () => Promise<void>; userChoice: Promise<{ outcome: string }> };
declare global {
  interface Window {
    __installPrompt?: InstallPrompt | null;
  }
}

export function SwRegister() {
  useEffect(() => {
    if ("serviceWorker" in navigator && process.env.NODE_ENV === "production") {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
    // Chrome/Edge/Android: keep the install prompt so Inställningar can offer an install button
    const keep = (e: Event) => {
      e.preventDefault();
      window.__installPrompt = e as InstallPrompt;
      window.dispatchEvent(new Event("installable"));
    };
    const done = () => {
      window.__installPrompt = null;
      window.dispatchEvent(new Event("installable"));
    };
    window.addEventListener("beforeinstallprompt", keep);
    window.addEventListener("appinstalled", done);
    return () => {
      window.removeEventListener("beforeinstallprompt", keep);
      window.removeEventListener("appinstalled", done);
    };
  }, []);
  return null;
}
