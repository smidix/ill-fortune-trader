"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { AccountSwitcher } from "./AccountSwitcher";
import { IconBook, IconChart, IconGear, IconLogout, IconRobot, IconSidebar, IconSpark } from "./Icons";
import { useSnap } from "./LiveProvider";
import { LockToday } from "./LockToday";
import { LogoBird, LogoWordmark } from "./Logo";
import { syncAppearance } from "@/lib/appearance";
import { subscribeRunning } from "@/lib/aiStream";
import { ScreenTimeTracker } from "./ScreenTimeTracker";
import { TradeSounds } from "./TradeSounds";
import { VoiceWidget } from "./VoiceWidget";

const NAV = [
  { href: "/", label: "Trading", icon: IconChart },
  { href: "/journal", label: "Journal", icon: IconBook },
  { href: "/ai", label: "AI", icon: IconSpark },
  { href: "/agents", label: "Agenter", icon: IconRobot },
];

export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const { conn, snap } = useSnap();
  const feed = snap?.feed;
  const [collapsed, setCollapsed] = useState(false);
  const [aiBusy, setAiBusy] = useState(0);
  useEffect(() => subscribeRunning(setAiBusy), []);

  useEffect(() => {
    try {
      setCollapsed(localStorage.getItem("sidebar") === "collapsed");
    } catch {}
    syncAppearance(); // colours chosen on another device
  }, []);
  const toggle = () => {
    setCollapsed((c) => {
      try {
        localStorage.setItem("sidebar", c ? "open" : "collapsed");
      } catch {}
      return !c;
    });
    // charts listen for this to re-measure after the sidebar animation
    setTimeout(() => window.dispatchEvent(new Event("resize")), 260);
  };
  const logout = async () => {
    await fetch("/api/logout", { method: "POST" });
    window.location.href = "/login";
  };
  const connLabel = conn === "live" ? "Live" : conn === "connecting" ? "Ansluter…" : "Offline";

  return (
    <div className={`shell ${collapsed ? "collapsed" : ""}`}>
      <aside className="sidebar">
        <div className="brand">
          {collapsed ? <LogoBird height={22} /> : <LogoWordmark height={22} />}
        </div>
        <nav className="nav">
          {NAV.map(({ href, label, icon: I }) => (
            <Link key={href} href={href} className={`nav-item ${path === href ? "active" : ""}`} title={collapsed ? label : undefined}>
              <I />
              <span className="nav-label">{label}</span>
              {href === "/ai" && aiBusy > 0 && <span className="spin-sm nav-busy" title="AI:n svarar" />}
            </Link>
          ))}
        </nav>
        <div className="sidebar-foot">
          <AccountSwitcher collapsed={collapsed} />
          <div className="row small muted conn" title={connLabel}>
            <span className={`dot ${conn === "live" ? "on" : conn === "connecting" ? "wait" : "off"}`} />
            <span className="nav-label">{connLabel}</span>
          </div>
          <div className="row" style={{ gap: 4 }}>
            <button className="icon-btn" onClick={toggle} title={collapsed ? "Fäll ut menyn" : "Fäll in menyn"} aria-label="Fäll in eller ut menyn">
              <IconSidebar />
            </button>
            <Link href="/settings" className={`icon-btn ${path === "/settings" ? "on" : ""}`} title="Inställningar" aria-label="Inställningar">
              <IconGear size={16} />
            </Link>
            <LockToday variant="icon" />
            <button className="icon-btn" onClick={logout} title="Logga ut" aria-label="Logga ut">
              <IconLogout />
            </button>
          </div>
        </div>
      </aside>
      <main className="main">
        {feed && !feed.ok && (
          <div className="feed-alert" role="alert">
            <span className="dot off" />
            <span>
              <strong>Priserna står still</strong> – {feed.reason}. Servern försöker återansluta till MT5
              {feed.stale_min >= 10 ? " och startar om terminalen vid behov." : "."} Agenterna väntar tills priserna kommer igen.
            </span>
          </div>
        )}
        {children}
      </main>
      <VoiceWidget />
      <TradeSounds />
      <ScreenTimeTracker />
      <nav className="tabbar">
        {NAV.map(({ href, label, icon: I }) => (
          <Link key={href} href={href} className={path === href ? "active" : ""}>
            <I size={22} />
            {label}
            {href === "/ai" && aiBusy > 0 && <span className="spin-sm tab-busy" />}
          </Link>
        ))}
        <Link href="/settings" className={`tab-gear ${path === "/settings" ? "active" : ""}`} aria-label="Inställningar">
          <IconGear size={22} />
        </Link>
      </nav>
    </div>
  );
}
