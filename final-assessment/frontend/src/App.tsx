import AppBar from "@mui/material/AppBar";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import Container from "@mui/material/Container";
import Toolbar from "@mui/material/Toolbar";
import Typography from "@mui/material/Typography";
import { useState } from "react";
import { ResidualChart, RotorChart } from "./components/Charts";
import { SensorCard } from "./components/SensorCard";
import { StatCard } from "./components/StatCard";
import { VehiclePicker } from "./components/VehiclePicker";
import { formatNumber, formatSigned } from "./format";
import { SENSOR_ORDER, SENSOR_TITLES, type ConnectionState, type Estimate } from "./types";
import { useVehicleStream } from "./useVehicleStream";
import { useVehicles } from "./useVehicles";

const CONNECTION: Record<ConnectionState, { label: string; color: "success" | "warning" | "default" }> = {
  open: { label: "Подключено", color: "success" },
  connecting: { label: "Подключение", color: "warning" },
  closed: { label: "Нет связи с сервисом", color: "default" },
};

const MODELS: Record<string, { title: string; note: string }> = {
  rotor_pm: { title: "Основная", note: "с датчиками статора" },
  rotor_pm_fallback: { title: "Резервная", note: "без датчиков статора" },
};

const grid = (columns: string) => ({
  display: "grid",
  gap: 2,
  gridTemplateColumns: { xs: "1fr", md: columns },
});

/** Подпись к оценке ротора: запас до предела магнитов или время сессии. */
function rotorNote(estimate: Estimate): string {
  const magnet = estimate.magnet;
  if (!magnet) return `время сессии ${formatNumber(estimate.t_s / 60)} мин`;
  const margin =
    magnet.margin_c >= 0
      ? `до предела магнитов ${formatNumber(magnet.margin_c, 0)} °C`
      : `выше предела магнитов на ${formatNumber(-magnet.margin_c, 0)} °C`;
  return `${margin}, потеря индукции ${formatNumber(magnet.remanence_loss_pct)} %`;
}

/** Подпись к измерению на стенде: ошибка оценки, если измерение есть. */
function referenceNote(estimate: Estimate): string {
  if (estimate.reference_pm === null) return "в автомобиле недоступно";
  const estimateError = estimate.rotor_estimate - estimate.reference_pm;
  return `ошибка оценки ${formatSigned(estimateError)} °C`;
}

/** Подпись к точности оценки: почему она пониженная или что история накоплена. */
function accuracyNote(estimate: Estimate): string {
  if (estimate.sensor_alarm) return "сработала проверка датчика";
  return estimate.warmup_left_s > 0 ? "накопление истории" : "история накоплена";
}

/** Текст предупреждения о сработавшей проверке датчика. */
function sensorAlarmText(estimate: Estimate): string {
  const title = estimate.suspect_sensor ? SENSOR_TITLES[estimate.suspect_sensor] : undefined;
  const readings = title ? `Показания датчика «${title}»` : "Показания одного из датчиков статора";
  return `${readings} расходятся с прогнозом. Оценку ротора дает резервная модель без датчиков статора, она менее точна.`;
}

export default function App() {
  const { vehicles, refresh } = useVehicles();
  const [chosen, setChosen] = useState<string | null>(null);
  // Пока пользователь ничего не выбрал, показывается первый автомобиль из списка.
  const selected = vehicles.find((item) => item.vehicle_id === chosen) ?? vehicles[0] ?? null;
  const vehicleId = selected?.vehicle_id ?? null;
  const { state, points, latest } = useVehicleStream(vehicleId);
  const model = latest ? MODELS[latest.model_used] : undefined;

  return (
    <>
      <AppBar position="static" color="default" elevation={0} sx={{ borderBottom: 1, borderColor: "divider" }}>
        <Toolbar sx={{ gap: 2, flexWrap: "wrap", py: 1 }}>
          <Typography variant="h6" component="h1" sx={{ flexGrow: 1 }}>
            Виртуальный датчик температуры ротора
          </Typography>
          <VehiclePicker vehicles={vehicles} selected={selected} onSelect={setChosen} onOpen={refresh} />
          {vehicleId ? (
            <Chip label={CONNECTION[state].label} color={CONNECTION[state].color} variant="outlined" />
          ) : (
            <Chip label="Автомобиль не выбран" variant="outlined" />
          )}
        </Toolbar>
      </AppBar>

      <Container maxWidth="lg" sx={{ py: 3, display: "grid", gap: 2 }}>
        {!vehicleId && (
          <Alert severity="info">
            Сервис еще не получал данных ни от одного автомобиля. Запустите имитатор командой{" "}
            <code>docker compose --profile demo up -d</code>: автомобиль появится в списке сам.
          </Alert>
        )}
        {vehicleId && !latest && (
          <Alert severity="info">Автомобиль {vehicleId} выбран, новых данных от него пока нет.</Alert>
        )}
        {latest?.sensor_alarm && <Alert severity="error">{sensorAlarmText(latest)}</Alert>}
        {latest?.magnet?.warning && (
          <Alert severity="warning">
            Магниты ротора близки к пределу: запас по оценке {formatNumber(latest.magnet.margin_c, 0)} °C при пороге{" "}
            {formatNumber(latest.magnet.warning_margin_c, 0)} °C. Порог складывается из{" "}
            {formatNumber(latest.magnet.time_reserve_c, 0)} °C резерва, чтобы успеть снизить нагрузку: даже при самом
            быстром нагреве в данных это больше 5 минут. Еще {formatNumber(latest.magnet.error_allowance_c, 0)} °C
            добавлены на ошибку оценки: на горячем роторе модель занижает температуру.
          </Alert>
        )}
        {latest && !latest.sensor_alarm && latest.low_confidence && (
          <Alert severity="warning">
            Идет накопление истории после подключения: оценка менее точна еще примерно{" "}
            {Math.ceil(latest.warmup_left_s / 60)} мин.
          </Alert>
        )}

        <Box sx={grid("repeat(4, 1fr)")}>
          <StatCard
            title="Оценка температуры ротора"
            value={latest ? formatNumber(latest.rotor_estimate) : "-"}
            unit="°C"
            note={latest ? rotorNote(latest) : undefined}
          />
          <StatCard
            title="Измерение на стенде"
            value={latest && latest.reference_pm !== null ? formatNumber(latest.reference_pm) : "-"}
            unit="°C"
            note={latest ? referenceNote(latest) : undefined}
          />
          <StatCard
            title="Модель"
            value={latest ? (model?.title ?? latest.model_used) : "-"}
            note={model?.note}
          />
          <StatCard
            title="Точность оценки"
            value={latest ? (latest.low_confidence ? "Пониженная" : "Обычная") : "-"}
            note={latest ? accuracyNote(latest) : undefined}
          />
        </Box>

        <RotorChart points={points} />

        <Box sx={grid("repeat(3, 1fr)")}>
          {SENSOR_ORDER.map((sensor) => (
            <SensorCard
              key={sensor}
              title={SENSOR_TITLES[sensor]}
              status={latest?.sensors[sensor]}
              suspect={latest?.suspect_sensor === sensor}
            />
          ))}
        </Box>

        <ResidualChart points={points} />
      </Container>
    </>
  );
}
