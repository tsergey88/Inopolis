import AppBar from "@mui/material/AppBar";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import Container from "@mui/material/Container";
import TextField from "@mui/material/TextField";
import Toolbar from "@mui/material/Toolbar";
import Typography from "@mui/material/Typography";
import { useState } from "react";
import { ResidualChart, RotorChart } from "./components/Charts";
import { SensorCard } from "./components/SensorCard";
import { StatCard } from "./components/StatCard";
import { SENSOR_ORDER, SENSOR_TITLES, type ConnectionState } from "./types";
import { useVehicleStream } from "./useVehicleStream";

const CONNECTION: Record<ConnectionState, { label: string; color: "success" | "warning" | "default" }> = {
  open: { label: "Подключено", color: "success" },
  connecting: { label: "Подключение", color: "warning" },
  closed: { label: "Нет связи с сервисом", color: "default" },
};

const MODEL_TITLES: Record<string, string> = {
  rotor_pm: "Основная",
  rotor_pm_fallback: "Резервная",
};

const grid = (columns: string) => ({
  display: "grid",
  gap: 2,
  gridTemplateColumns: { xs: "1fr", md: columns },
});

export default function App() {
  const [vehicleId, setVehicleId] = useState("sim-sample");
  const [draft, setDraft] = useState(vehicleId);
  const { state, points, latest } = useVehicleStream(vehicleId);

  const error = latest && latest.reference_pm !== null ? latest.rotor_estimate - latest.reference_pm : null;
  const warmupLeft = latest ? Math.max(0, 1200 - latest.elapsed_s) : 0;

  return (
    <>
      <AppBar position="static" color="default" elevation={0} sx={{ borderBottom: 1, borderColor: "divider" }}>
        <Toolbar sx={{ gap: 2, flexWrap: "wrap", py: 1 }}>
          <Typography variant="h6" component="h1" sx={{ flexGrow: 1 }}>
            Виртуальный датчик температуры ротора
          </Typography>
          <TextField
            size="small"
            label="Автомобиль"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && draft.trim()) setVehicleId(draft.trim());
            }}
            onBlur={() => draft.trim() && setVehicleId(draft.trim())}
          />
          <Chip label={CONNECTION[state].label} color={CONNECTION[state].color} variant="outlined" />
        </Toolbar>
      </AppBar>

      <Container maxWidth="lg" sx={{ py: 3, display: "grid", gap: 2 }}>
        {!latest && (
          <Alert severity="info">
            Данных для автомобиля {vehicleId} пока нет. Запустите имитатор командой{" "}
            <code>docker compose --profile demo up -d</code>.
          </Alert>
        )}
        {latest?.sensor_alarm && (
          <Alert severity="error">
            Показания датчика «{SENSOR_TITLES[latest.suspect_sensor ?? ""] ?? "статора"}» расходятся с прогнозом.
            Оценка ротора считается резервной моделью без датчиков статора и менее точна.
          </Alert>
        )}
        {latest && !latest.sensor_alarm && latest.low_confidence && (
          <Alert severity="warning">
            Идет накопление истории после подключения: оценка менее точна еще примерно{" "}
            {Math.ceil(warmupLeft / 60)} мин.
          </Alert>
        )}

        <Box sx={grid("repeat(4, 1fr)")}>
          <StatCard
            title="Оценка температуры ротора"
            value={latest ? latest.rotor_estimate.toFixed(1) : "-"}
            unit="°C"
            note={latest ? `время сессии ${(latest.t_s / 60).toFixed(1)} мин` : undefined}
          />
          <StatCard
            title="Измерение на стенде"
            value={latest && latest.reference_pm !== null ? latest.reference_pm.toFixed(1) : "-"}
            unit="°C"
            note={
              error !== null
                ? `ошибка оценки ${error >= 0 ? "+" : ""}${error.toFixed(1)} °C`
                : latest
                  ? "в автомобиле недоступно"
                  : undefined
            }
          />
          <StatCard
            title="Модель"
            value={latest ? MODEL_TITLES[latest.model_used] ?? latest.model_used : "-"}
            note={
              !latest
                ? undefined
                : latest.model_used === "rotor_pm_fallback"
                  ? "без датчиков статора"
                  : "с датчиками статора"
            }
          />
          <StatCard
            title="Точность оценки"
            value={latest ? (latest.low_confidence ? "Пониженная" : "Обычная") : "-"}
            note={
              !latest
                ? undefined
                : latest.sensor_alarm
                  ? "сработала проверка датчика"
                  : warmupLeft > 0
                    ? "накопление истории"
                    : "история накоплена"
            }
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
