"use client";
// An agent's avatar: its emoji (or first letter) on its colour.
export function AgentAvatar({ emoji, color, name, size = 38, dim = false }: {
  emoji?: string | null; color?: string | null; name: string; size?: number; dim?: boolean;
}) {
  return (
    <span className={`ag-avatar av-${color || "blue"} ${dim ? "dim" : ""}`} aria-hidden
      style={{ width: size, height: size, fontSize: emoji ? size * 0.5 : size * 0.42 }}>
      {emoji || (name || "?").trim().charAt(0).toUpperCase()}
    </span>
  );
}
