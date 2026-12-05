export const usd = (v: number, sign = false) =>
  (sign && v > 0 ? "+" : "") +
  v.toLocaleString("sv-SE", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const num = (v: number, digits = 2) =>
  v.toLocaleString("sv-SE", { minimumFractionDigits: digits, maximumFractionDigits: digits });

export const pct = (v: number) => `${(v * 100).toLocaleString("sv-SE", { maximumFractionDigits: 1 })} %`;

export const time = (unix: number) =>
  new Date(unix * 1000).toLocaleString("sv-SE", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

export const dayKey = (unix: number) => {
  const d = new Date(unix * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};


export const tone = (v: number) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
