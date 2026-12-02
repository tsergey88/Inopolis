// Цвета рядов закреплены за сигналами: один сигнал везде одного цвета.
// Те же цвета используются на графиках в ноутбуках.

export const SERIES = {
  estimate: "#2a78d6",
  reference: "#eb6834",
  stator_winding: "#2a78d6",
  stator_tooth: "#1baf7a",
  stator_yoke: "#eda100",
} as const;

export const SERIES_DARK = {
  estimate: "#3987e5",
  reference: "#d95926",
  stator_winding: "#3987e5",
  stator_tooth: "#199e70",
  stator_yoke: "#c98500",
} as const;
