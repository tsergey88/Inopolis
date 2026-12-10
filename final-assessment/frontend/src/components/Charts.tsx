import Paper from "@mui/material/Paper";
import Typography from "@mui/material/Typography";
import { useTheme } from "@mui/material/styles";
import { ChartsReferenceLine } from "@mui/x-charts/ChartsReferenceLine";
import { LineChart } from "@mui/x-charts/LineChart";
import { formatNumber } from "../format";
import { SERIES, SERIES_DARK } from "../palette";
import { SENSOR_ORDER, SENSOR_TITLES, type Estimate } from "../types";

// Шкала расхождения всегда показывает хотя бы полтора порога, чтобы линии
// порога не прижимались к краю, и оставляет 10 % поля над наибольшим значением.
const RESIDUAL_MIN_SCALE = 1.5;
const RESIDUAL_AXIS_PADDING = 1.1;

const minutes = (seconds: number) => formatNumber(seconds / 60);
const degrees = (value: number | null) => (value === null ? "" : `${formatNumber(value)} °C`);

function useSeriesColors() {
  return useTheme().palette.mode === "dark" ? SERIES_DARK : SERIES;
}

/** Оценка температуры ротора и измерение со стенда, если оно есть. */
export function RotorChart({ points }: { points: Estimate[] }) {
  const colors = useSeriesColors();
  const hasReference = points.some((point) => point.reference_pm !== null);
  const dataset = points.map((point) => ({
    t: point.t_s,
    estimate: point.rotor_estimate,
    reference: point.reference_pm,
  }));
  return (
    <Paper variant="outlined" sx={{ p: 2, minWidth: 0 }}>
      <Typography variant="subtitle1">Температура ротора</Typography>
      <LineChart
        height={300}
        dataset={dataset}
        skipAnimation
        localeText={{ noData: "Нет данных", loading: "Загрузка" }}
        grid={{ horizontal: true }}
        xAxis={[{ dataKey: "t", label: "время сессии, мин", valueFormatter: minutes }]}
        yAxis={[{ label: "°C" }]}
        series={[
          {
            dataKey: "estimate",
            label: "Оценка модели",
            color: colors.estimate,
            showMark: false,
            valueFormatter: degrees,
          },
          ...(hasReference
            ? [
                {
                  dataKey: "reference",
                  label: "Измерение на стенде",
                  color: colors.reference,
                  showMark: false,
                  valueFormatter: degrees,
                },
              ]
            : []),
        ]}
      />
    </Paper>
  );
}

/** Расхождение датчиков статора в долях порога: срабатывание при выходе за плюс-минус единицу. */
export function ResidualChart({ points }: { points: Estimate[] }) {
  const colors = useSeriesColors();
  const dataset = points.map((point) => {
    const row: Record<string, number> = { t: point.t_s };
    for (const sensor of SENSOR_ORDER) {
      const status = point.sensors[sensor];
      row[sensor] = status ? status.residual / status.threshold : 0;
    }
    return row;
  });
  const worst = Math.max(
    RESIDUAL_MIN_SCALE,
    ...dataset.flatMap((row) => SENSOR_ORDER.map((s) => Math.abs(row[s]))),
  );
  const limit = worst * RESIDUAL_AXIS_PADDING;
  return (
    <Paper variant="outlined" sx={{ p: 2, minWidth: 0 }}>
      <Typography variant="subtitle1">Расхождение датчиков статора с прогнозом</Typography>
      <Typography variant="body2" color="text.secondary">
        В долях порога срабатывания. Выход за пунктирную линию означает вероятную неисправность датчика.
      </Typography>
      <LineChart
        height={260}
        dataset={dataset}
        skipAnimation
        localeText={{ noData: "Нет данных", loading: "Загрузка" }}
        grid={{ horizontal: true }}
        xAxis={[{ dataKey: "t", label: "время сессии, мин", valueFormatter: minutes }]}
        yAxis={[{ min: -limit, max: limit }]}
        series={SENSOR_ORDER.map((sensor) => ({
          dataKey: sensor,
          label: SENSOR_TITLES[sensor],
          color: colors[sensor],
          showMark: false,
          valueFormatter: (value: number | null) => (value === null ? "" : `${formatNumber(value, 2)} порога`),
        }))}
      >
        <ChartsReferenceLine y={1} lineStyle={{ strokeDasharray: "6 4" }} />
        <ChartsReferenceLine y={-1} lineStyle={{ strokeDasharray: "6 4" }} />
      </LineChart>
    </Paper>
  );
}
