import type { Trade } from "./api";

const moneyFormat = new Intl.NumberFormat("es-US", {
  style: "currency",
  currency: "USD",
});
const signedMoneyFormat = new Intl.NumberFormat("es-US", {
  style: "currency",
  currency: "USD",
  signDisplay: "exceptZero",
});
const percentFormat = new Intl.NumberFormat("es-US", {
  style: "percent",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const signedPercentFormat = new Intl.NumberFormat("es-US", {
  style: "percent",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  signDisplay: "exceptZero",
});
const momentFormat = new Intl.DateTimeFormat("es", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});

export const money = (value: number) => moneyFormat.format(value);
export const signedMoney = (value: number) => signedMoneyFormat.format(value);
export const percent = (value: number) => percentFormat.format(value);
export const signedPercent = (value: number) => signedPercentFormat.format(value);
export const moment = (value: string) => momentFormat.format(new Date(value));
export const clockTime = (value: string) =>
  new Date(value).toLocaleTimeString("es", { hour: "2-digit", minute: "2-digit" });
export const tone = (value: number) =>
  value > 0 ? "gain" : value < 0 ? "loss" : "";

export function tradeLabel(trade: Trade) {
  if (trade.direction === "short") return trade.opens ? "Abre corto" : "Cierra corto";
  return trade.opens ? "Compra" : "Venta";
}

/** Tiempo transcurrido entre dos momentos en segundos: "2 h 29 min". */
export function duration(start: number, end: number) {
  const total = Math.max(Math.floor((end - start) / 60), 0);
  const days = Math.floor(total / 1440);
  const hours = Math.floor(total / 60) % 24;
  if (days) return `${days} d ${hours} h`;
  return hours ? `${hours} h ${total % 60} min` : `${total} min`;
}
