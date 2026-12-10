// Формат ответа сервиса. Совпадает со схемой Estimate в src/serving/schemas.py.

export interface SensorStatus {
  measured: number;
  predicted: number;
  residual: number;
  threshold: number;
  alarm: boolean;
}

export interface MagnetStatus {
  series: string;
  tmax_c: number;
  margin_c: number;
  remanence_loss_pct: number;
  warning: boolean;
  warning_margin_c: number;
  time_reserve_c: number;
  error_allowance_c: number;
}

export interface Estimate {
  vehicle_id: string;
  session_id: string | null;
  t_s: number;
  rotor_estimate: number;
  magnet: MagnetStatus | null;
  model_used: string;
  low_confidence: boolean;
  elapsed_s: number;
  warmup_left_s: number;
  sensor_alarm: boolean;
  suspect_sensor: string | null;
  sensors: Record<string, SensorStatus>;
  reference_pm: number | null;
}

/** Автомобиль из списка сервиса. Совпадает со схемой VehicleInfo. */
export interface VehicleInfo {
  vehicle_id: string;
  description: string | null;
  session_id: string | null;
  last_t_s: number | null;
}

export type ConnectionState = "connecting" | "open" | "closed";

export const SENSOR_ORDER = ["stator_winding", "stator_tooth", "stator_yoke"] as const;

export const SENSOR_TITLES: Record<string, string> = {
  stator_winding: "Обмотка статора",
  stator_tooth: "Зубец статора",
  stator_yoke: "Ярмо статора",
};
