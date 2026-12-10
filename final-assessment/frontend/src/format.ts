// Числа в интерфейсе выводятся по-русски: с десятичной запятой.

/** Число с заданным числом знаков после запятой, например 12,3. */
export function formatNumber(value: number, digits = 1): string {
  return value.toLocaleString("ru-RU", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: false,
  });
}

/** Число со знаком: +1,5 или -0,7. */
export function formatSigned(value: number, digits = 1): string {
  return `${value >= 0 ? "+" : ""}${formatNumber(value, digits)}`;
}
