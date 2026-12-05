// Indicators offered in the chart menu (KLineChart built-ins). main = drawn on the price pane.
export const INDICATORS: { name: string; label: string; main: boolean }[] = [
  { name: "MA", label: "MA", main: true },
  { name: "EMA", label: "EMA", main: true },
  { name: "BOLL", label: "Bollinger", main: true },
  { name: "SESSIONS", label: "Sessioner (Asien, London, NY AM, NY PM)", main: true },
  { name: "FVG", label: "Fair value gaps", main: true },
  { name: "VOL", label: "Volym", main: false },
  { name: "RSI", label: "RSI", main: false },
  { name: "MACD", label: "MACD", main: false },
];

