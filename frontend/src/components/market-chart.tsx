"use client";

import {
  CandlestickSeries,
  ColorType,
  createChart,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";

type Bar = {
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
};

const apiBase =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

export function MarketChart({ symbol }: { symbol: string }) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState("Cargando velas IEX…");

  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;

    const chart = createChart(element, {
      width: element.clientWidth,
      height: 330,
      layout: {
        background: { type: ColorType.Solid, color: "#10141d" },
        textColor: "#8993a5",
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: "#1d2430" },
        horzLines: { color: "#1d2430" },
      },
      rightPriceScale: { borderColor: "#293140" },
      timeScale: { borderColor: "#293140", timeVisible: true },
      crosshair: { vertLine: { color: "#5c687d" }, horzLine: { color: "#5c687d" } },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#3dd6a2",
      downColor: "#ff6b78",
      borderVisible: false,
      wickUpColor: "#3dd6a2",
      wickDownColor: "#ff6b78",
    });
    const resizeObserver = new ResizeObserver(() => {
      chart.applyOptions({ width: element.clientWidth });
    });
    resizeObserver.observe(element);
    const controller = new AbortController();

    async function loadBars() {
      try {
        const response = await fetch(
          `${apiBase}/api/market-data/${symbol}/bars?timeframe=1Day&days=365`,
          { signal: controller.signal, cache: "no-store" },
        );
        if (!response.ok) throw new Error(`API devolvió HTTP ${response.status}`);
        const payload = (await response.json()) as { bars: Bar[]; feed: string };
        series.setData(
          payload.bars.map((bar) => ({
            time: bar.timestamp.slice(0, 10),
            open: bar.open,
            high: bar.high,
            low: bar.low,
            close: bar.close,
          })),
        );
        chart.timeScale().fitContent();
        setStatus(`${payload.bars.length} barras · ${payload.feed.toUpperCase()}`);
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setStatus(error instanceof Error ? error.message : "Error al cargar el gráfico");
      }
    }

    void loadBars();
    return () => {
      controller.abort();
      resizeObserver.disconnect();
      chart.remove();
    };
  }, [symbol]);

  return (
    <div>
      <div className="chart-frame" ref={containerRef} />
      <div className="chart-status">{status}</div>
    </div>
  );
}
