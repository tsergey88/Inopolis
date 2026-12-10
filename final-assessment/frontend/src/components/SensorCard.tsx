import CheckCircleOutlineIcon from "@mui/icons-material/CheckCircleOutlineOutlined";
import ErrorOutlineIcon from "@mui/icons-material/ErrorOutlineOutlined";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import LinearProgress from "@mui/material/LinearProgress";
import Paper from "@mui/material/Paper";
import Stack from "@mui/material/Stack";
import Typography from "@mui/material/Typography";
import { formatNumber, formatSigned } from "../format";
import type { SensorStatus } from "../types";

interface Props {
  title: string;
  status: SensorStatus | undefined;
  suspect: boolean;
}

const format = (value: number | undefined) => (value === undefined ? "-" : formatNumber(value));

/** Состояние одного датчика статора: показание, прогноз и расхождение относительно порога. */
export function SensorCard({ title, status, suspect }: Props) {
  const ratio = status ? Math.min(Math.abs(status.residual) / status.threshold, 1) : 0;
  const alarm = status?.alarm ?? false;
  return (
    <Paper variant="outlined" sx={{ p: 2, minWidth: 0 }}>
      <Stack direction="row" sx={{ justifyContent: "space-between", alignItems: "center", gap: 1 }}>
        <Typography variant="subtitle1">{title}</Typography>
        {!status ? (
          <Chip size="small" variant="outlined" label="Нет данных" />
        ) : alarm ? (
          <Chip
            size="small"
            color="error"
            icon={<ErrorOutlineIcon />}
            label={suspect ? "Вероятная неисправность" : "Расхождение"}
          />
        ) : (
          <Chip size="small" color="success" variant="outlined" icon={<CheckCircleOutlineIcon />} label="В норме" />
        )}
      </Stack>
      <Box sx={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 1, mt: 1.5 }}>
        <Box>
          <Typography variant="caption" color="text.secondary">
            Показание
          </Typography>
          <Typography sx={{ fontVariantNumeric: "tabular-nums" }}>{format(status?.measured)} °C</Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary">
            Прогноз
          </Typography>
          <Typography sx={{ fontVariantNumeric: "tabular-nums" }}>{format(status?.predicted)} °C</Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary">
            Расхождение
          </Typography>
          <Typography sx={{ fontVariantNumeric: "tabular-nums" }}>
            {status ? formatSigned(status.residual) : "-"} °C
          </Typography>
        </Box>
      </Box>
      <LinearProgress
        variant="determinate"
        value={ratio * 100}
        color={alarm ? "error" : "primary"}
        sx={{ mt: 1.5, height: 6, borderRadius: 3 }}
        aria-label={`Расхождение относительно порога, датчик: ${title}`}
      />
      <Typography variant="caption" color="text.secondary">
        Порог срабатывания {format(status?.threshold)} °C
      </Typography>
    </Paper>
  );
}
