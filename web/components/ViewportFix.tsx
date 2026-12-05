"use client";
import { useEffect } from "react";

/**
 * iOS home-screen apps (WebKit bug 301994, iOS 26.1+ and again on 27): the page starts under the status bar but
 * env(safe-area-inset-top) reads 0 and the viewport is that much shorter than the screen (the system draws the
 * missing strip at the bottom). When that happens, use the missing height as the top inset (`--sat-fb`), so the
 * headers clear the clock and battery. Once iOS reports a real inset again the fallback is 0 and unused.
 */
export function ViewportFix() {
  useEffect(() => {
    const nav = navigator as Navigator & { standalone?: boolean };
    const standalone = nav.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
    if (!standalone) return;
    const probe = document.createElement("div");
    probe.style.cssText = "position:fixed;top:0;left:0;width:0;visibility:hidden;pointer-events:none;height:env(safe-area-inset-top)";
    document.body.appendChild(probe);
    const root = document.documentElement;
    const fix = () => {
      const portrait = window.innerHeight >= window.innerWidth;
      const screenH = portrait ? Math.max(screen.width, screen.height) : Math.min(screen.width, screen.height);
      const gap = Math.round(screenH - window.innerHeight);
      const fb = portrait && probe.offsetHeight < 1 && gap >= 20 && gap <= 90 ? gap : 0;
      root.style.setProperty("--sat-fb", `${fb}px`);
    };
    fix();
    const later = () => requestAnimationFrame(fix);
    window.addEventListener("resize", later);
    window.visualViewport?.addEventListener("resize", later);
    window.addEventListener("orientationchange", later);
    return () => {
      window.removeEventListener("resize", later);
      window.visualViewport?.removeEventListener("resize", later);
      window.removeEventListener("orientationchange", later);
      probe.remove();
    };
  }, []);
  return null;
}
