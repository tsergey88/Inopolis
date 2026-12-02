import InfoOutlinedIcon from "@mui/icons-material/InfoOutlined";
import Autocomplete from "@mui/material/Autocomplete";
import Box from "@mui/material/Box";
import IconButton from "@mui/material/IconButton";
import Stack from "@mui/material/Stack";
import TextField from "@mui/material/TextField";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import type { VehicleInfo } from "../types";

interface Props {
  vehicles: VehicleInfo[];
  selected: VehicleInfo | null;
  onSelect: (vehicleId: string) => void;
  onOpen: () => void;
}

const NO_DESCRIPTION = "Описание не передано";

/** Выбор автомобиля из списка сервиса и значок с его описанием. */
export function VehiclePicker({ vehicles, selected, onSelect, onOpen }: Props) {
  const description = selected?.description ?? NO_DESCRIPTION;
  return (
    <Stack direction="row" sx={{ alignItems: "center", gap: 0.5 }}>
      <Autocomplete
        size="small"
        sx={{ width: 260 }}
        options={vehicles}
        // Значение всегда задано явно (объект или null): иначе компонент не покажет
        // автомобиль, выбранный автоматически после загрузки списка.
        value={selected}
        getOptionLabel={(option) => option.vehicle_id}
        isOptionEqualToValue={(option, value) => option.vehicle_id === value.vehicle_id}
        onOpen={onOpen}
        onChange={(_, value) => {
          if (value !== null) onSelect(value.vehicle_id);
        }}
        clearIcon={null}
        noOptionsText="Автомобилей пока нет"
        renderOption={({ key, ...props }, option) => (
          <Box component="li" key={key} {...props} sx={{ display: "block !important" }}>
            <Typography variant="body1">{option.vehicle_id}</Typography>
            <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: "normal" }}>
              {option.description ?? NO_DESCRIPTION}
            </Typography>
          </Box>
        )}
        slotProps={{ paper: { sx: { minWidth: 380 } } }}
        renderInput={(params) => <TextField {...params} label="Автомобиль" />}
      />
      {selected && (
        // Подсказка открывается при наведении, при переходе с клавиатуры и по нажатию.
        <Tooltip
          title={description}
          arrow
          enterTouchDelay={0}
          leaveTouchDelay={6000}
          slotProps={{ tooltip: { sx: { fontSize: 13, lineHeight: 1.5, maxWidth: 340 } } }}
        >
          <IconButton size="small" aria-label={`Описание автомобиля ${selected.vehicle_id}: ${description}`}>
            <InfoOutlinedIcon fontSize="small" />
          </IconButton>
        </Tooltip>
      )}
    </Stack>
  );
}
