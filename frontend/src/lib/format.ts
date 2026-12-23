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

export type TradeWithResult = Trade & { label: string; result: number | null };

/** Resultado de cada cierre contra el precio promedio de apertura visible. */
export function withResults(trades: Trade[]): TradeWithResult[] {
  // Cantidad positiva: largo. Negativa: corto.
  const held = new Map<string, { quantity: number; average: number }>();
  return [...trades]
    .sort((a, b) => a.filled_at.localeCompare(b.filled_at))
    .map((trade) => {
      const lot = held.get(trade.symbol) ?? { quantity: 0, average: 0 };
      const signed = trade.side === "buy" ? trade.quantity : -trade.quantity;
      const isShort = lot.quantity < 0 || trade.opens_short;
      let result: number | null = null;
      if (trade.side === "buy" ? lot.quantity >= 0 : trade.opens_short) {
        const quantity = lot.quantity + signed;
        lot.average =
          (lot.average * lot.quantity + trade.price * signed) / quantity;
        lot.quantity = quantity;
      } else if (Math.abs(lot.quantity) >= trade.quantity - 1e-6) {
        result = (lot.average - trade.price) * signed;
        lot.quantity += signed;
      }
      held.set(trade.symbol, lot);
      const label = isShort
        ? trade.opens_short
          ? "Abre corto"
          : "Cierra corto"
        : trade.side === "buy"
          ? "Compra"
          : "Venta";
      return { ...trade, label, result };
    })
    .reverse();
}
