"use client";
// Activity shown like the voice call's lyrics (components/Lyrics.tsx): a fixed-height area that fades out at the top
// and bottom, one entry at a time lit up in the middle, the newest at the bottom. Scroll (wheel/touch) to move up and
// down through earlier entries - each one snaps to the middle; new entries glide in while you are at the newest.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

export interface FeedItem {
  key: string | number;
  ts: number;            // unix seconds
  label: string;         // e.g. "Avvaktar", "Köp", "Lärdom"
  tone?: "buy" | "sell" | "ai" | "good" | "bad" | "info" | "muted";
  text: string;
  detail?: string;       // the AI's full reasoning, shown under the lit entry
}

const when = (ts: number) =>
  new Date(ts * 1000).toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

export function Feed({ items, height = 170, empty = "Inget än" }: { items: FeedItem[]; height?: number; empty?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [lit, setLit] = useState(items.length - 1);
  const atEnd = useRef(true);
  const count = useRef(items.length);

  const centre = useCallback((i: number, smooth: boolean) => {
    const el = box.current;
    const row = el?.children[i] as HTMLElement | undefined;
    if (!el || !row) return;
    el.scrollTo({ top: row.offsetTop - el.clientHeight / 2 + row.offsetHeight / 2, behavior: smooth ? "smooth" : "auto" });
  }, []);

  // which entry is in the middle now
  const onScroll = () => {
    const el = box.current;
    if (!el) return;
    const mid = el.scrollTop + el.clientHeight / 2;
    let best = 0, dist = Infinity;
    Array.from(el.children).forEach((c, i) => {
      const r = c as HTMLElement;
      const d = Math.abs(r.offsetTop + r.offsetHeight / 2 - mid);
      if (d < dist) { dist = d; best = i; }
    });
    setLit(best);
    atEnd.current = best >= el.children.length - 1;
  };

  // a new entry: glide to it, unless you have scrolled back to read
  useLayoutEffect(() => {
    const grew = items.length > count.current;
    count.current = items.length;
    if (atEnd.current) {
      setLit(items.length - 1);
      centre(items.length - 1, grew);
    }
  }, [items, centre]);
  useEffect(() => centre(items.length - 1, false), []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!items.length) return <div className="feed feed-empty" style={{ height: Math.min(height, 80) }}><div className="feed-row lit"><div className="feed-text">{empty}</div></div></div>;
  return (
    <div className="feed" ref={box} onScroll={onScroll} style={{ height, ["--pad" as string]: `${height / 2 - 20}px` }} aria-live="polite">
      {items.map((x, i) => (
        <div key={x.key} className={`feed-row t-${x.tone ?? "info"} ${i === lit ? "lit" : Math.abs(i - lit) === 1 ? "near" : ""}`}
          onClick={() => centre(i, true)}>
          <div className="feed-meta"><span className="feed-label">{x.label}</span> · {when(x.ts)}</div>
          <div className="feed-text">{x.text}</div>
          {x.detail && i === lit && <div className="feed-detail">{x.detail}</div>}
        </div>
      ))}
    </div>
  );
}
