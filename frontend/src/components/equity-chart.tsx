"use client";

import {
  AreaSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { usePolling, type EquityPoint } from "@/lib/api";
import { money, signedMoney, signedPercent, tone } from "@/lib/format";
import { chartOptions, chartTime } from "./market-chart";

const PERIODS = [
  { value: "1D", label: "Hoy" },
  { value: "1W", label: "Semana" },
  { value: "1M", label: "Mes" },
  { value: "1A", label: "Año" },
];

export function EquityChart() {
  const [period, setPeriod] = useState("1M");
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const { data, error } = usePolling<{ points: EquityPoint[] }>(
    `/api/account/history?period=${period}`,
    60_000,
  );
  const points = data?.points;
  const change =
    points && points.length > 1
      ? points[points.length - 1].equity - points[0].equity
      : null;

  useEffect(() => {
    if (!containerRef.current) return;
    const chart = createChart(containerRef.current, chartOptions);
    chartRef.current = chart;
    seriesRef.current = chart.addSeries(AreaSeries, {
      lineColor: "#338ced",
      topColor: "#338ced40",
      bottomColor: "#338ced00",
      lineWidth: 2,
      priceLineVisible: false,
      priceFormat: { type: "custom", formatter: money, minMove: 0.01 },
    });
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, []);

  useEffect(() => {
    seriesRef.current?.setData(
      (points ?? []).map((point) => ({
        time: chartTime(point.time),
        value: point.equity,
      })),
    );
    chartRef.current?.timeScale().fitContent();
  }, [points]);

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2>Tu cuenta en el tiempo</h2>
          <p className={change === null ? "muted" : tone(change)}>
            {change === null || !points
              ? "Cambio del periodo: —"
              : `${signedMoney(change)} (${signedPercent(change / points[0].equity)}) en el periodo`}
          </p>
        </div>
        <div className="segmented" role="group" aria-label="Periodo">
          {PERIODS.map((item) => (
            <button
              key={item.value}
              type="button"
              aria-pressed={item.value === period}
              onClick={() => setPeriod(item.value)}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>
      <div className="chart-frame equity">
        <div
          className="chart-canvas"
          ref={containerRef}
          role="img"
          aria-label="Valor de la cuenta Paper"
        />
        {!points?.length && (
          <p className="chart-message">
            {error || (points ? "Alpaca aún no tiene historial de este periodo." : "Cargando historial…")}
          </p>
        )}
      </div>
    </section>
  );
}
