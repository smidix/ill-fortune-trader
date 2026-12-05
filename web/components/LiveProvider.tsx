"use client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, bridge } from "@/lib/api";
import type { Snapshot, Tick } from "@/lib/types";

type Conn = "connecting" | "live" | "offline";
type Listener = (t: Tick) => void;

interface Core {
  snap: Snapshot | null;
  conn: Conn;
  refresh: () => Promise<void>;
  onTick: (fn: Listener) => () => void;
  epoch: number; // +1 each time the price stream comes back after a break: charts reload their bars
}
interface Live extends Core {
  ticks: Record<string, Tick>;
}

// Two contexts: ticks change several times a second, the snapshot about once a second.
// Big components (the workspace grid) read only Core so they don't re-render on every tick.
const Ctx = createContext<Core | null>(null);
const TickCtx = createContext<Record<string, Tick>>({});

export function LiveProvider({ children }: { children: ReactNode }) {
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [ticks, setTicks] = useState<Record<string, Tick>>({});
  const [conn, setConn] = useState<Conn>("connecting");
  const [epoch, setEpoch] = useState(0);
  const listeners = useRef(new Set<Listener>());

  const refresh = useCallback(async () => {
    try {
      setSnap(await bridge<Snapshot>("snapshot"));
    } catch {
      /* WS will retry */
    }
  }, []);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let stopped = false;
    let retry = 0;
    let timer: ReturnType<typeof setTimeout>;
    let opened = 0; // successful connections so far
    let lastMsg = Date.now();
    // React state is updated at most once per frame, and not at all while a panel is being dragged (the
    // latest values are applied the moment the drag ends): ticks arrive up to 10x/s per symbol.
    const dragging = () => document.body.classList.contains("ws-dragging");
    let pendTicks: Record<string, Tick> = {};
    let pendSnap: Snapshot | null = null;
    let frame = 0;
    const flush = () => {
      frame = 0;
      if (dragging()) return;
      if (pendSnap) {
        setSnap(pendSnap);
        pendSnap = null;
      }
      if (Object.keys(pendTicks).length) {
        const t = pendTicks;
        pendTicks = {};
        setTicks((x) => ({ ...x, ...t }));
      }
    };
    const schedule = () => {
      if (!frame && !dragging()) frame = requestAnimationFrame(flush);
    };
    window.addEventListener("ws-drag-end", flush);

    let busy = false; // fetching a ticket: one connection attempt at a time
    const connect = async () => {
      if (busy || stopped) return;
      busy = true;
      setConn("connecting");
      try {
        const { ticket, url } = await api<{ ticket: string; url: string }>("/api/ws-ticket", { method: "POST" });
        if (stopped) return;
        const sock = new WebSocket(`${url}?ticket=${encodeURIComponent(ticket)}`);
        ws = sock;
        lastMsg = Date.now();
        sock.onopen = () => {
          retry = 0;
          lastMsg = Date.now();
          setConn("live");
          if (opened++) setEpoch((e) => e + 1); // a reconnect: ticks were missed meanwhile
        };
        sock.onmessage = (ev) => {
          lastMsg = Date.now();
          const m = JSON.parse(ev.data);
          if (m.type === "snapshot") {
            const { type: _t, ...rest } = m;
            pendSnap = rest as Snapshot;
            schedule();
            if (ws && ws.readyState === WebSocket.OPEN && !(ws as WebSocket & { _sub?: boolean })._sub) {
              ws.send(JSON.stringify({ type: "subscribe", symbols: rest.symbols }));
              (ws as WebSocket & { _sub?: boolean })._sub = true;
            }
          } else if (m.type === "tick") {
            const t = m as Tick;
            listeners.current.forEach((fn) => fn(t));
            pendTicks[t.symbol] = t;
            schedule();
          }
        };
        sock.onclose = () => {
          if (stopped || ws !== sock) return; // an abandoned socket closing late
          ws = null;
          setConn("offline");
          timer = setTimeout(connect, Math.min(1000 * 2 ** retry++, 15000));
        };
      } catch {
        if (stopped) return;
        setConn("offline");
        timer = setTimeout(connect, Math.min(1000 * 2 ** retry++, 15000));
      } finally {
        busy = false;
      }
    };

    // The bridge sends a snapshot every second, so a silent socket is a dead one - typically after sleep, a
    // network switch or the app in the background, where the browser may not notice for minutes and the chart
    // just stops moving. Drop it and connect again at once.
    const STALE_MS = 8000;
    const restart = () => {
      const old = ws;
      ws = null;
      if (old) {
        old.onclose = null;
        old.onmessage = null;
        try { old.close(); } catch {}
      }
      clearTimeout(timer);
      retry = 0;
      connect();
    };
    const check = () => {
      if (stopped || document.visibilityState !== "visible") return;
      if (!ws) return; // a retry is already scheduled / connecting
      if (ws.readyState > 1 || Date.now() - lastMsg > STALE_MS) restart();
    };
    const wd = setInterval(check, 2000);
    refresh();
    connect();
    const onVis = () => {
      if (document.visibilityState !== "visible") return;
      if (!ws) { clearTimeout(timer); retry = 0; connect(); } else check();
    };
    document.addEventListener("visibilitychange", onVis);
    window.addEventListener("online", onVis);
    return () => {
      stopped = true;
      clearTimeout(timer);
      clearInterval(wd);
      cancelAnimationFrame(frame);
      window.removeEventListener("online", onVis);
      window.removeEventListener("ws-drag-end", flush);
      document.removeEventListener("visibilitychange", onVis);
      ws?.close();
    };
  }, [refresh]);

  const onTick = useCallback((fn: Listener) => {
    listeners.current.add(fn);
    return () => {
      listeners.current.delete(fn);
    };
  }, []);

  const core = useMemo(() => ({ snap, conn, refresh, onTick, epoch }), [snap, conn, refresh, onTick, epoch]);
  return (
    <Ctx.Provider value={core}>
      <TickCtx.Provider value={ticks}>{children}</TickCtx.Provider>
    </Ctx.Provider>
  );
}

/** Snapshot, connection state and tick subscription. Does not re-render on ticks. */
export function useSnap(): Core {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSnap outside LiveProvider");
  return v;
}

/** Everything including the latest tick per symbol (re-renders on every tick). */
export function useLive(): Live {
  const core = useSnap();
  const ticks = useContext(TickCtx);
  return { ...core, ticks };
}

export function useTick(symbol: string): Tick | undefined {
  return useContext(TickCtx)[symbol];
}
