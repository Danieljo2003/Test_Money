"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { authClient } from "@/lib/auth/client";

const apiBase =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

export type Mode =
  | "trend"
  | "test1"
  | "test2"
  | "long_short"
  | "candles"
  | "protected";
export type PositionControlMode = "normal" | "thirty" | "autonomous";
export type StrategyPerformance = {
  strategy_key: string;
  label: string;
  closed_trades: number;
  winning_trades: number;
  realized_pl: number;
  unrealized_pl: number;
  open_positions: number;
  return_percent: number;
};
export type Protection = {
  max_loss: number;
  protect_from: number;
  give_back_percent: number;
  max_losing_minutes: number;
};
export type Account = {
  status: string;
  cash: number;
  equity: number;
  last_equity: number;
};
export type TradingAccountConnection = {
  connected: boolean;
  account_number?: string | null;
  status?: string;
};
export type Position = {
  symbol: string;
  quantity: number;
  side: string;
  average_entry_price: number;
  market_value: number;
  unrealized_pl: number;
  unrealized_pl_percent: number;
};
export type ScanEntry = {
  symbol: string;
  direction: "long" | "short" | "exit" | "none";
  reason: string;
  last_bar_at?: string;
  previous_close?: number | null;
  close?: number;
  entry_level?: number;
  exit_level?: number;
  uptrend?: boolean;
  day_average?: number;
};
export type Scan = {
  generated_at: string;
  market: { is_open: boolean; next_open: string; next_close: string };
  universe_count: number;
  screened_count: number;
  symbols: ScanEntry[];
};
export type Trade = {
  id: string;
  symbol: string;
  side: "buy" | "sell";
  quantity: number;
  price: number;
  filled_at: string;
  opens: boolean;
  direction: "long" | "short";
  result: number | null;
  opened_at: string | null;
};
export type ActivityEvent = {
  id: string;
  kind: "buy" | "sell" | "stop" | "blocked" | "exit_submitted";
  symbol: string | null;
  text: string;
  status?: string;
  at: string;
};
export type BotStatus = {
  mode: Mode;
  position_control_mode: PositionControlMode;
  protection: Protection;
  armed: boolean;
  emergency_stop: boolean;
  aggression_level: number;
  crypto_trading_enabled: boolean;
  equity_entries_enabled: boolean;
  equity_breakout_enabled: boolean;
  equity_universe_count: number;
  crypto_universe_count: number;
  paper_ai_agent_enabled: boolean;
  ai_agent_model: string;
  strategy_comparison_enabled: boolean;
  strategy_performance: StrategyPerformance[];
  symbols: string[];
  crypto_symbols: string[];
  max_open_positions: number;
  max_asset_exposure: number;
  managed_positions: {
    symbol: string;
    stop_loss: number | null;
    take_profit: number | null;
  }[];
  last_cycle: string | null;
  last_decision: string;
  last_error: string | null;
  last_order: {
    client_order_id: string;
    broker_order_id: string | null;
    symbol: string;
    side: string;
    quantity: number;
    status: string;
  } | null;
};
export type Bar = {
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
};
export type EquityPoint = { time: number; equity: number };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const tokenResult = await authClient.token();
  if (tokenResult.error) {
    throw new Error(tokenResult.error.message || "No se pudo validar la sesión.");
  }
  const token = tokenResult.data?.token;
  if (!token) throw new Error("Inicia sesión para consultar el backend.");
  const headers = new Headers(init?.headers);
  headers.set("Authorization", `Bearer ${token}`);

  let response: Response;
  try {
    response = await fetch(`${apiBase}${path}`, {
      cache: "no-store",
      ...init,
      headers,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new Error(
      `No hay conexión con el backend en ${apiBase}. Comprueba que esté encendido.`,
    );
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { detail?: unknown }
      | null;
    throw new Error(
      typeof body?.detail === "string"
        ? body.detail
        : `El backend respondió con el error ${response.status}.`,
    );
  }
  return (await response.json()) as T;
}

export function post<T>(path: string, body?: object): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
}

/** Consulta `path` cada `intervalMs` y conserva el último dato si una falla. */
export function usePolling<T>(path: string, intervalMs: number) {
  const [result, setResult] = useState<{ path: string; data: T } | null>(null);
  const [failure, setFailure] = useState<{ path: string; error: string } | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timeoutId = 0;
    async function load() {
      try {
        const data = await request<T>(path, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setResult({ path, data });
        setFailure(null);
      } catch (error) {
        if (controller.signal.aborted) return;
        setFailure({
          path,
          error: error instanceof Error ? error.message : "Error inesperado.",
        });
      }
      timeoutId = window.setTimeout(() => void load(), intervalMs);
    }
    timeoutId = window.setTimeout(() => void load(), 0);
    return () => {
      controller.abort();
      window.clearTimeout(timeoutId);
    };
  }, [path, intervalMs, version]);

  const refresh = useCallback(() => setVersion((current) => current + 1), []);
  return {
    data: result?.path === path ? result.data : null,
    error: failure?.path === path ? failure.error : "",
    refresh,
  };
}

function subscribeToSeconds(onChange: () => void) {
  const intervalId = window.setInterval(onChange, 1000);
  return () => window.clearInterval(intervalId);
}

/** Segundos desde 1970; 0 mientras el servidor genera la página. */
export function useNow() {
  return useSyncExternalStore(
    subscribeToSeconds,
    () => Math.floor(Date.now() / 1000),
    () => 0,
  );
}
