import { useCallback, useEffect, useState } from "react";
import { API_URL } from "./useVehicleStream";

const REFRESH_MS = 5000;

/** Список автомобилей, известных сервису. Обновляется периодически и по запросу. */
export function useVehicles(): { vehicles: string[]; refresh: () => void } {
  const [vehicles, setVehicles] = useState<string[]>([]);

  const refresh = useCallback(() => {
    fetch(`${API_URL}/vehicles`)
      .then((response) => (response.ok ? response.json() : []))
      .then((list: string[]) => setVehicles(list))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  return { vehicles, refresh };
}
