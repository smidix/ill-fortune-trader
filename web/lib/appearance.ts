// Appearance settings: accent colour and candle colours. Applied as CSS variables on <html>, cached in
// localStorage (applied before first paint by the inline script in app/layout.tsx) and saved on the server
// (/api/settings key "appearance") so they follow the owner between phone and computer.

export type Accent = "white" | "blue" | "purple" | "orange" | "green";
export type CandlePreset = "standard" | "classic" | "mono" | "colorblind" | "custom";
export interface Appearance {
  accent: Accent;
  candles: CandlePreset;
  up: string; // only used for "custom"
  down: string;
}

export const ACCENTS: { value: Accent; label: string; swatch: string }[] = [
  { value: "white", label: "Vit", swatch: "#f2f2f4" },
  { value: "blue", label: "Blå", swatch: "#0a84ff" },
  { value: "purple", label: "Lila", swatch: "#a383ff" },
  { value: "orange", label: "Orange", swatch: "#f28c28" },
  { value: "green", label: "Grön", swatch: "#3ccf8e" },
];

// [up, down] per preset; null = the theme's own --up/--down
export const CANDLES: { value: CandlePreset; label: string; colors: [string, string] | null }[] = [
  { value: "standard", label: "Standard", colors: null },
  { value: "classic", label: "Klassisk", colors: ["#22c55e", "#ef4444"] },
  { value: "mono", label: "Monokrom", colors: ["#e8e8ed", "#5c5c63"] },
  { value: "colorblind", label: "Blå / orange", colors: ["#3b82f6", "#f59e0b"] },
  { value: "custom", label: "Egna", colors: null },
];

export const DEFAULT_APPEARANCE: Appearance = { accent: "white", candles: "standard", up: "#26a69a", down: "#ef5350" };
const KEY = "appearance";

export function applyAppearance(a: Appearance) {
  const root = document.documentElement;
  root.dataset.accent = a.accent;
  const preset = CANDLES.find((c) => c.value === a.candles);
  const colors = a.candles === "custom" ? [a.up, a.down] : preset?.colors;
  if (colors) {
    root.style.setProperty("--candle-up", colors[0]);
    root.style.setProperty("--candle-down", colors[1]);
  } else {
    root.style.removeProperty("--candle-up");
    root.style.removeProperty("--candle-down");
  }
  window.dispatchEvent(new Event("appearance"));
}

export function loadLocal(): Appearance {
  try {
    return { ...DEFAULT_APPEARANCE, ...JSON.parse(localStorage.getItem(KEY) || "{}") };
  } catch {
    return DEFAULT_APPEARANCE;
  }
}

export async function saveAppearance(a: Appearance) {
  applyAppearance(a);
  try {
    localStorage.setItem(KEY, JSON.stringify(a));
  } catch {}
  await fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key: KEY, value: a }) }).catch(() => {});
}

/** Pull the server copy (set on another device) and apply it if it differs. */
export async function syncAppearance(): Promise<Appearance> {
  const local = loadLocal();
  try {
    const r = await fetch(`/api/settings?key=${KEY}`);
    const { value } = (await r.json()) as { value: Partial<Appearance> | null };
    if (value) {
      const merged = { ...DEFAULT_APPEARANCE, ...value };
      if (JSON.stringify(merged) !== JSON.stringify(local)) {
        applyAppearance(merged);
        try {
          localStorage.setItem(KEY, JSON.stringify(merged));
        } catch {}
      }
      return merged;
    }
  } catch {}
  return local;
}

// Runs before React (inline in <head>) so there is no flash of the default colours.
export const EARLY_SCRIPT = `try{var a=JSON.parse(localStorage.getItem("appearance")||"{}");var r=document.documentElement;r.dataset.accent=a.accent||"white";var c={classic:["#22c55e","#ef4444"],mono:["#e8e8ed","#5c5c63"],colorblind:["#3b82f6","#f59e0b"]}[a.candles];if(a.candles==="custom")c=[a.up,a.down];if(c){r.style.setProperty("--candle-up",c[0]);r.style.setProperty("--candle-down",c[1]);}}catch(e){}`;
