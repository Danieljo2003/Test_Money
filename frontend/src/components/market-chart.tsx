"use client";

import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  LineStyle,
  type AutoscaleInfo,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { usePolling, type Bar, type Mode } from "@/lib/api";
import { money, type TradeWithResult } from "@/lib/format";

const CANDLE_SECONDS = 300;
const VISIBLE_CANDLES = 156;
// Un nivel más lejano aplastaría las velas; se ve igual en la lista lateral.
const MAX_LEVEL_DISTANCE = 0.06;

/** La librería dibuja en UTC; se desplaza a la hora local de quien mira. */
export function chartTime(value: string | number) {
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  return (date.getTime() / 1000 - date.getTimezoneOffset() * 60) as UTCTimestamp;
}

export const chartOptions = {
  autoSize: true,
  layout: {
    background: { type: ColorType.Solid, color: "transparent" },
    textColor: "#94a0b0",
    attributionLogo: false,
  },
  grid: {
    vertLines: { visible: false },
    horzLines: { color: "#1e2630" },
  },
  rightPriceScale: { borderVisible: false },
  timeScale: { borderColor: "#27313d", timeVisible: true, secondsVisible: false },
  crosshair: {
    vertLine: { color: "#5d6a7a", labelBackgroundColor: "#2b3644" },
    horzLine: { color: "#5d6a7a", labelBackgroundColor: "#2b3644" },
  },
  localization: { locale: "es" },
} as const;

export function MarketChart({
  mode,
  symbol,
  averageEntry,
  entryLevel,
  exitLevel,
  dayAverage,
  stop,
  trades,
}: {
  mode: Mode;
  symbol: string;
  averageEntry?: number;
  entryLevel?: number;
  exitLevel?: number;
  dayAverage?: number;
  stop?: number | null;
  trades: TradeWithResult[];
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const linesRef = useRef<IPriceLine[]>([]);
  const shownSymbol = useRef("");
  const { data, error } = usePolling<{ bars: Bar[] }>(
    `/api/market-data/${symbol}/bars?timeframe=5Min&days=14&regular_hours=true`,
    30_000,
  );

  useEffect(() => {
    if (!containerRef.current) return;
    const chart = createChart(containerRef.current, chartOptions);
    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#2fbf8f",
      downColor: "#eb6263",
      borderVisible: false,
      wickUpColor: "#2fbf8f",
      wickDownColor: "#eb6263",
    });
    chartRef.current = chart;
    seriesRef.current = series;
    markersRef.current = createSeriesMarkers(series, []);
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      markersRef.current = null;
      linesRef.current = [];
      shownSymbol.current = "";
    };
  }, []);

  useEffect(() => {
    const bars = data?.bars ?? [];
    seriesRef.current?.setData(
      bars.map((bar) => ({
        time: chartTime(bar.timestamp),
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
      })),
    );
    const first = bars[0];
    markersRef.current?.setMarkers(
      trades
        .filter(
          (trade) =>
            trade.symbol === symbol &&
            first &&
            Date.parse(trade.filled_at) >= Date.parse(first.timestamp),
        )
        .map((trade) => {
          const seconds = Date.parse(trade.filled_at) / 1000;
          const isBuy = trade.side === "buy";
          return {
            time: chartTime(seconds - (seconds % CANDLE_SECONDS)),
            position: isBuy ? ("belowBar" as const) : ("aboveBar" as const),
            shape: isBuy ? ("arrowUp" as const) : ("arrowDown" as const),
            color: isBuy ? "#338ced" : "#e76624",
            text: `${trade.label} ${money(trade.price)}`,
          };
        })
        .sort((a, b) => a.time - b.time),
    );
    // Solo se reencuadra al cambiar de acción, para no mover el zoom elegido.
    if (bars.length && shownSymbol.current !== symbol) {
      shownSymbol.current = symbol;
      chartRef.current?.timeScale().setVisibleLogicalRange({
        from: bars.length - VISIBLE_CANDLES,
        to: bars.length + 4,
      });
    }
  }, [data, symbol, trades]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    for (const line of linesRef.current) series.removePriceLine(line);
    const isTrend = mode === "trend";
    const levels = [
      averageEntry
        ? { title: "Tu entrada", price: averageEntry, color: "#94a0b0" }
        : {
            title: isTrend ? "Compra sobre" : "Sube sobre",
            price: entryLevel,
            color: "#338ced",
          },
      isTrend
        ? { title: "Vende bajo", price: exitLevel, color: "#e76624" }
        : {
            title: "Baja bajo",
            price: averageEntry ? undefined : exitLevel,
            color: "#e76624",
          },
      { title: "Promedio del día", price: dayAverage, color: "#d28e05" },
      { title: "Stop", price: stop, color: "#eb6263" },
    ];
    linesRef.current = levels.flatMap(({ title, price, color }) =>
      price
        ? series.createPriceLine({
            price,
            color,
            title,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
          })
        : [],
    );
    const prices = levels.flatMap(({ price }) => price || []);
    series.applyOptions({
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) => {
        const info = original();
        if (!info?.priceRange) return info;
        const { minValue, maxValue } = info.priceRange;
        const near = prices.filter(
          (price) =>
            price > minValue * (1 - MAX_LEVEL_DISTANCE) &&
            price < maxValue * (1 + MAX_LEVEL_DISTANCE),
        );
        return {
          ...info,
          priceRange: {
            minValue: Math.min(minValue, ...near),
            maxValue: Math.max(maxValue, ...near),
          },
        };
      },
    });
  }, [mode, averageEntry, entryLevel, exitLevel, dayAverage, stop]);

  return (
    <div className="chart-frame market">
      <div
        className="chart-canvas"
        ref={containerRef}
        role="img"
        aria-label={`Velas de 5 minutos de ${symbol}`}
      />
      {!data?.bars.length && (
        <p className="chart-message">
          {error || (data ? "No hay velas recientes." : "Cargando velas…")}
        </p>
      )}
    </div>
  );
}
