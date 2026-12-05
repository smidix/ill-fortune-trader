"use client";
// The ask price on the chart, next to the bid (the candles and the last-price mark are bid prices, like MT5).
// The gap between the two lines is the spread: a buy opens and a sell's SL/TP closes at the ask, so this line shows
// how close a short position is to its SL or TP. HTML over the canvas, glued to its price like TradeHandles.
import type { Chart } from "klinecharts";
import { useEffect, useRef } from "react";
import { useTick } from "./LiveProvider";

const PANE = "candle_pane";

export function AskLine({ chart, symbol, ready }: { chart: Chart | null; symbol: string; ready: number }) {
  const tick = useTick(symbol);
  const ask = tick && tick.ask > 0 && tick.ask > tick.bid ? tick.ask : null;
  const row = useRef<HTMLDivElement>(null);
  const priceRef = useRef<number | null>(ask);
  priceRef.current = ask;
  const digits = ask === null ? 2 : ask >= 100 ? 2 : ask >= 10 ? 3 : 5;

  useEffect(() => {
    if (!chart) return;
    let raf = 0;
    let lastSig = "";
    const loop = () => {
      raf = requestAnimationFrame(loop);
      const node = row.current;
      const price = priceRef.current;
      if (!node || price === null || document.body.classList.contains("ws-dragging")) return;
      const main = chart.getSize(PANE, "main" as never);
      if (!main) return;
      const c = chart.convertToPixel({ value: price }, { paneId: PANE, absolute: true }) as { y?: number };
      if (c.y === undefined) return;
      const top = main.top ?? 0;
      const off = c.y < top || c.y > top + main.height;
      const y = Math.round(c.y * 2) / 2;
      const sig = `${y}|${off}|${main.width}`;
      if (sig === lastSig) return;
      lastSig = sig;
      node.style.transform = `translateY(${y}px)`;
      node.style.setProperty("--main-w", `${main.width}px`);
      node.dataset.off = off ? "1" : "";
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [chart, ready]);

  if (ask === null) return null;
  return (
    <div className="ask-layer" aria-hidden>
      <div ref={row} className="ask-row">
        <div className="ask-line" />
        <div className="ask-tag num">{ask.toFixed(digits)}</div>
      </div>
    </div>
  );
}
