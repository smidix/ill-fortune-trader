"use client";
import { useEffect, useRef, useState } from "react";

/** Renders a number that briefly flashes green/red when it changes. */
export function Flash({ value, children, className = "" }: { value: number; children: React.ReactNode; className?: string }) {
  const prev = useRef(value);
  const [state, setState] = useState<{ dir: "" | "up" | "down"; n: number }>({ dir: "", n: 0 });
  useEffect(() => {
    if (value !== prev.current) {
      setState((s) => ({ dir: value > prev.current ? "up" : "down", n: s.n + 1 }));
      prev.current = value;
    }
  }, [value]);
  return (
    <span key={state.n} className={`num ${className} ${state.dir ? `flash-${state.dir}` : ""}`}>
      {children}
    </span>
  );
}
