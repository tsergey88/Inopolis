import { useEffect, useRef, useState } from "react";
import type { ConnectionState, Estimate } from "./types";

export const API_URL: string = import.meta.env.VITE_API_URL ?? "http://localhost:8000";
// Сколько последних отсчетов держать на графике.
const MAX_POINTS = 720;
// Как часто перерисовывать экран. Сообщения могут приходить десятки раз
// в секунду, перерисовка на каждое из них была бы лишней нагрузкой.
const FLUSH_MS = 250;
const RECONNECT_MS = 2000;

export interface VehicleStream {
  state: ConnectionState;
  points: Estimate[];
  latest: Estimate | null;
}

function wsUrl(vehicleId: string): string {
  return `${API_URL.replace(/^http/, "ws")}/ws/${encodeURIComponent(vehicleId)}`;
}

/** Подписка на поток оценок одного автомобиля с автоматическим переподключением. */
export function useVehicleStream(vehicleId: string | null): VehicleStream {
  const [state, setState] = useState<ConnectionState>("connecting");
  const [points, setPoints] = useState<Estimate[]>([]);
  const buffer = useRef<Estimate[]>([]);

  useEffect(() => {
    let socket: WebSocket | null = null;
    let reconnect: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    buffer.current = [];
    setPoints([]);
    if (vehicleId === null) {
      setState("closed");
      return;
    }

    // Последняя известная оценка: чтобы экран не был пустым до первого сообщения.
    fetch(`${API_URL}/vehicles/${encodeURIComponent(vehicleId)}/latest`)
      .then((response) => (response.ok ? response.json() : null))
      .then((estimate: Estimate | null) => {
        if (estimate && !stopped && buffer.current.length === 0) {
          setPoints((current) => (current.length === 0 ? [estimate] : current));
        }
      })
      .catch(() => undefined);

    const open = () => {
      if (stopped) return;
      setState("connecting");
      socket = new WebSocket(wsUrl(vehicleId));
      socket.onopen = () => setState("open");
      socket.onmessage = (event) => {
        buffer.current.push(JSON.parse(event.data) as Estimate);
      };
      socket.onclose = () => {
        if (stopped) return;
        setState("closed");
        reconnect = setTimeout(open, RECONNECT_MS);
      };
      socket.onerror = () => socket?.close();
    };
    open();

    const flush = setInterval(() => {
      if (buffer.current.length === 0) return;
      const incoming = buffer.current;
      buffer.current = [];
      setPoints((current) => {
        const last = current[current.length - 1];
        const first = incoming[0];
        // Новая сессия или время пошло назад: начинаем график заново.
        const restarted =
          last !== undefined && (first.session_id !== last.session_id || first.t_s < last.t_s);
        const merged = restarted ? incoming : current.concat(incoming);
        return merged.slice(-MAX_POINTS);
      });
    }, FLUSH_MS);

    return () => {
      stopped = true;
      clearInterval(flush);
      clearTimeout(reconnect);
      socket?.close();
    };
  }, [vehicleId]);

  return { state, points, latest: points.length > 0 ? points[points.length - 1] : null };
}
