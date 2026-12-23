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

export type TradeWithResult = Trade & { result: number | null };

/** Resultado de cada venta contra el costo promedio de las compras visibles. */
export function withResults(trades: Trade[]): TradeWithResult[] {
  const held = new Map<string, { quantity: number; cost: number }>();
  return [...trades]
    .sort((a, b) => a.filled_at.localeCompare(b.filled_at))
    .map((trade) => {
      const lot = held.get(trade.symbol) ?? { quantity: 0, cost: 0 };
      let result: number | null = null;
      if (trade.side === "buy") {
        lot.quantity += trade.quantity;
        lot.cost += trade.quantity * trade.price;
      } else if (lot.quantity >= trade.quantity - 1e-6 && lot.quantity > 0) {
        const cost = (lot.cost / lot.quantity) * trade.quantity;
        result = trade.quantity * trade.price - cost;
        lot.quantity -= trade.quantity;
        lot.cost -= cost;
      }
      held.set(trade.symbol, lot);
      return { ...trade, result };
    })
    .reverse();
}
