"use client";

import { AreaSeries, ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { post, usePolling } from "@/lib/api";

type Decision = {
  activo: string;
  accion: "COMPRAR" | "VENDER" | "MANTENER" | "ESPERAR";
  puntuacion: number;
  cantidad: number;
  precio_entrada: number;
  stop_loss: number;
  objetivo: number;
  motivo: string;
  clase: string;
  precio: number | null;
  regimen_1h: string | null;
  regimen_1d: string | null;
  estrategia: string | null;
  senales: string[];
  componentes: Record<string, number | null> | null;
  beneficio_riesgo: number | null;
};
type MoneyRow = { invested: number; open_pnl: number; closed_pnl: number };
type StrategyRow = { strategy: string | null; trades: number; won: number; net_pnl: number };
type EquityPoint = { at: string; equity: number };
type Status = {
  armed: boolean;
  analyzing: boolean;
  guarding: boolean;
  data_configured: boolean;
  key_rejected: boolean;
  alpaca_connected: boolean;
  account: string | null;
  share: number | null;
  account_ready: boolean;
  other_accounts: { account: string | null; symbols: string[] }[];
  credits_used: number;
  credits_limit: number;
  last_error: string | null;
  buy_score: number;
  last_cycle: string | null;
  alerts: string[];
  decisions: Decision[];
  portfolio: {
    capital: number;
    equity: number;
    cash: number;
    money: MoneyRow & { groups: (MoneyRow & { group: string })[] };
    strategies: StrategyRow[];
    daily_loss: number;
    drawdown: number;
    max_drawdown: number;
    halted: boolean;
    net_realized: number;
    profit_factor: number | null;
    win_rate: number | null;
    trade_count: number;
    days_in_paper: number;
    real_checks: Record<string, boolean>;
    exposure: { group: string; used: number; limit: number }[];
    positions: {
      symbol: string;
      quantity: number;
      entry: number;
      last_price: number;
      stop: number;
      target: number;
      value: number;
      pnl: number;
    }[];
    pending: { id: string; symbol: string; side: string }[];
    trades: { symbol: string; net_pnl: number; reason: string; closed_at: string }[];
    equity_curve: EquityPoint[];
  };
};

const labels: Record<string, string> = {
  acciones_y_etf: "Acciones y ETF",
  divisas: "Divisas",
  criptomonedas: "Criptomonedas",
  materias_primas: "Materias primas",
  divisa: "Divisa",
  cripto: "Cripto",
  accion: "Acción",
  etf: "ETF",
  materia_prima: "Materia prima",
  tendencia_alcista: "Alcista",
  tendencia_bajista: "Bajista",
  lateral: "Lateral",
  volatilidad_extrema: "Volatilidad extrema",
  tendencia: "Tendencia",
  reversion: "Rebote",
  impulso: "Impulso",
  ruptura: "Ruptura de máximos",
  velas: "Patrón de velas",
  momento: "Momento",
  volumen: "Volumen",
  beneficio_riesgo: "Beneficio/riesgo",
  contexto: "Contexto",
  COMPRAR: "Comprar",
  VENDER: "Vender",
  MANTENER: "Mantener",
  ESPERAR: "Esperar",
};
const weights: Record<string, number> = {
  tendencia: 30,
  momento: 25,
  volumen: 15,
  beneficio_riesgo: 20,
  contexto: 10,
};
const money = new Intl.NumberFormat("es-US", { style: "currency", currency: "USD" });
const percent = new Intl.NumberFormat("es-US", { style: "percent", maximumFractionDigits: 1 });
const tone = (value: number) => (value > 0 ? "positive" : value < 0 ? "negative" : "");

function price(value: number | null) {
  if (!value) return "—";
  return value.toLocaleString("es-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: value < 10 ? 5 : 2,
  });
}

function EquityChart({ points }: { points: EquityPoint[] }) {
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const chart = createChart(element, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: "#94a0b0",
        attributionLogo: false,
      },
      grid: { vertLines: { visible: false }, horzLines: { color: "#242e3a" } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderColor: "#242e3a", timeVisible: true },
      handleScroll: false,
      handleScale: false,
    });
    const series = chart.addSeries(AreaSeries, {
      lineColor: "#338ced",
      topColor: "#338ced33",
      bottomColor: "#338ced05",
      lineWidth: 2,
      priceLineVisible: false,
    });
    // La librería exige tiempos únicos y ascendentes.
    const byTime = new Map(
      points.map((point) => [Math.floor(Date.parse(point.at) / 1000), point.equity]),
    );
    series.setData(
      [...byTime]
        .sort(([a], [b]) => a - b)
        .map(([time, value]) => ({ time: time as UTCTimestamp, value })),
    );
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [points]);

  return (
    <div
      className="equity-chart"
      ref={container}
      role="img"
      aria-label="Evolución del patrimonio simulado"
    />
  );
}

function Bar({ value, mark }: { value: number; mark?: number }) {
  return (
    <div className="bar" aria-hidden="true">
      <i style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} />
      {mark !== undefined && <b style={{ left: `${mark * 100}%` }} />}
    </div>
  );
}

function AssetDetail({ item }: { item: Decision }) {
  return (
    <article className="panel detail" aria-live="polite">
      <div className="panel-heading">
        <div>
          <h2>{item.activo}</h2>
          <span className="eyebrow">{labels[item.clase]}</span>
        </div>
        <span className={`action ${item.accion.toLowerCase()}`}>{labels[item.accion]}</span>
      </div>
      <p>{item.motivo}</p>
      {item.componentes && (
        <div className="bars">
          {Object.entries(item.componentes).map(([name, value]) => (
            <div key={name}>
              <div className="bar-label">
                <span>{labels[name]}</span>
                <span>
                  {value === null
                    ? "Sin dato, peso repartido"
                    : `${Math.round(value * weights[name])} de ${weights[name]}`}
                </span>
              </div>
              <Bar value={value ?? 0} />
            </div>
          ))}
        </div>
      )}
      <dl className="levels">
        <div>
          <dt>Estrategias con señal</dt>
          <dd>{item.senales.map((name) => labels[name]).join(", ") || "Ninguna"}</dd>
        </div>
        <div><dt>Entrada</dt><dd>{price(item.precio_entrada)}</dd></div>
        <div><dt>Stop loss</dt><dd>{price(item.stop_loss)}</dd></div>
        <div><dt>Objetivo</dt><dd>{price(item.objetivo)}</dd></div>
        <div><dt>Cantidad</dt><dd>{item.cantidad || "—"}</dd></div>
        <div>
          <dt>Beneficio/riesgo</dt>
          <dd>{item.beneficio_riesgo === null ? "—" : `${item.beneficio_riesgo.toFixed(1)} a 1`}</dd>
        </div>
      </dl>
    </article>
  );
}

function ShareForm({
  share, disabled, onSave,
}: {
  share: number;
  disabled: boolean;
  onSave: (percent: number) => void;
}) {
  const saved = Math.round(share * 1000) / 10;
  const [draft, setDraft] = useState<string | null>(null);
  const value = Number(draft ?? saved);
  const valid = value >= 5 && value <= 100;
  return (
    <form
      className="share-form"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(value);
        setDraft(null);
      }}
    >
      <label htmlFor="share">Parte de la cuenta para este bot</label>
      <div>
        <input
          id="share"
          type="number"
          min={5}
          max={100}
          step={0.5}
          required
          disabled={disabled}
          value={draft ?? saved}
          onChange={(event) => setDraft(event.target.value)}
        />
        <span>%</span>
        <button className="secondary-button" disabled={disabled || !valid || value === saved}>
          Guardar
        </button>
      </div>
      <small>
        {disabled
          ? "Pausa este bot para cambiarla."
          : "Entre 5% y 100%. Se calcula sobre el valor actual de la cuenta; el bot de 5 minutos usa el resto."}
      </small>
    </form>
  );
}

function signed(value: number) {
  // Evita mostrar «-$0.00» por redondeo.
  const cents = Math.round(value * 100) / 100 || 0;
  return `${cents > 0 ? "+" : ""}${money.format(cents)}`;
}

function MoneySummary({ status }: { status: Status }) {
  const { portfolio } = status;
  const { invested, open_pnl, closed_pnl, groups } = portfolio.money;
  const gained = open_pnl + closed_pnl;
  return (
    <section className="panel" id="dinero">
      <h2>Mi dinero</h2>
      <span className="eyebrow">
        {status.account
          ? `Dinero simulado de este bot en la cuenta de Alpaca ${status.account}`
          : "Dinero simulado de este bot"}
      </span>
      <dl className="money-figures">
        <div>
          <dt>Invertido ahora</dt>
          <dd>{money.format(invested)}</dd>
          <small>{money.format(portfolio.cash)} en efectivo</small>
        </div>
        <div>
          <dt>{gained < 0 ? "Perdido" : "Ganado"}</dt>
          <dd className={tone(gained)}>{signed(gained)}</dd>
          <small>{percent.format(Math.round((gained / portfolio.capital) * 1000) / 1000 || 0)} del capital inicial</small>
        </div>
        <div>
          <dt>Total</dt>
          <dd>{money.format(portfolio.equity)}</dd>
          <small>Empezó con {money.format(portfolio.capital)}</small>
        </div>
      </dl>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Clase</th><th className="number">Invertido ahora</th>
              <th className="number">En operaciones abiertas</th>
              <th className="number">En operaciones cerradas</th>
              <th className="number">Resultado</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((row) => (
              <tr key={row.group}>
                <td>{labels[row.group]}</td>
                <td className="number">{money.format(row.invested)}</td>
                <td className={`number ${tone(row.open_pnl)}`}>{signed(row.open_pnl)}</td>
                <td className={`number ${tone(row.closed_pnl)}`}>{signed(row.closed_pnl)}</td>
                <td className={`number ${tone(row.open_pnl + row.closed_pnl)}`}>
                  {signed(row.open_pnl + row.closed_pnl)}
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <th scope="row">Total</th>
              <td className="number">{money.format(invested)}</td>
              <td className={`number ${tone(open_pnl)}`}>{signed(open_pnl)}</td>
              <td className={`number ${tone(closed_pnl)}`}>{signed(closed_pnl)}</td>
              <td className={`number ${tone(gained)}`}>{signed(gained)}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      <small className="disclaimer">
        El resultado descuenta comisiones, no impuestos. Lo de operaciones abiertas cambia con el precio
        hasta que se cierran.
      </small>
    </section>
  );
}

export function MultiAssetPanel() {
  const { data: status, error: loadError, refresh } = usePolling<Status>(
    "/api/multiasset/status",
    10_000,
  );
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState("");
  const error = actionError || loadError;

  async function act(action: string, body?: object) {
    setBusy(true);
    setActionError("");
    try {
      await post(`/api/multiasset/${action}`, body);
      refresh();
    } catch (failure) {
      setActionError(failure instanceof Error ? failure.message : "El motor no está disponible.");
    } finally {
      setBusy(false);
    }
  }

  if (!status) {
    return (
      <section className="panel" id="multiactivo">
        <h2>Bot multiactivo</h2>
        <div className="empty-state" role={error ? "alert" : "status"}>
          {error || "Cargando la cartera simulada…"}
        </div>
      </section>
    );
  }

  const { portfolio, decisions } = status;
  const dataReady = status.data_configured && !status.key_rejected;
  const item = decisions.find((entry) => entry.activo === selected) ?? decisions[0];
  const checks: [string, string][] = [
    ["dias", `${portfolio.days_in_paper} de 90 días en simulación`],
    ["operaciones", `${portfolio.trade_count} de 100 operaciones`],
    ["ganancia_neta", `Ganancia neta realizada: ${money.format(portfolio.net_realized)}`],
    ["factor_beneficio", `Factor de beneficio: ${portfolio.profit_factor?.toFixed(2) ?? "sin datos"} (más de 1.3)`],
    ["caida_maxima", `Caída máxima: ${percent.format(portfolio.max_drawdown)} (menos de 10%)`],
  ];

  return (
    <>
      <MoneySummary status={status} />
      {status.other_accounts.map(({ account, symbols }) => (
        <div className="notice warning" role="status" key={account ?? "anterior"}>
          {account ? `La cuenta de Alpaca ${account}` : "La cuenta de Alpaca anterior"} quedó con
          posiciones registradas: {symbols.join(", ")}. Este bot no las vigila mientras esté conectada otra cuenta.
        </div>
      ))}

      <section className="portfolio-grid" id="multiactivo">
        <article className="panel">
          <div className="panel-heading">
            <div>
              <h2>Bot multiactivo</h2>
              <span className="eyebrow">
                {status.last_cycle
                  ? `Último análisis: ${new Date(status.last_cycle).toLocaleString("es")}`
                  : "Sin análisis todavía"}
              </span>
            </div>
            <div className="bot-actions">
              <button
                className="secondary-button"
                disabled={busy || status.analyzing || !dataReady}
                onClick={() => void act("analyze")}
              >
                {status.analyzing ? "Analizando…" : "Analizar sin operar"}
              </button>
              {status.armed ? (
                <button className="secondary-button" disabled={busy} onClick={() => void act("pause")}>
                  Pausar
                </button>
              ) : (
                <button
                  className="primary-button"
                  disabled={busy || !dataReady || portfolio.halted}
                  onClick={() => {
                    if (window.confirm(
                      "¿Iniciar el bot multiactivo? Enviará órdenes a Alpaca Paper para acciones, ETF y cripto, y simulará divisas y oro. No usa dinero real.",
                    )) void act("start", { confirmation: "START_PAPER" });
                  }}
                >
                  Iniciar simulación
                </button>
              )}
            </div>
          </div>
          <dl className="engine-figures">
            <div><dt>Efectivo</dt><dd>{money.format(portfolio.cash)}</dd></div>
            <div><dt>Pérdida de hoy (límite 3%)</dt><dd>{percent.format(portfolio.daily_loss)}</dd></div>
            <div><dt>Caída desde el pico (límite 10%)</dt><dd>{percent.format(portfolio.drawdown)}</dd></div>
            <div><dt>Aciertos</dt><dd>{portfolio.win_rate === null ? "—" : percent.format(portfolio.win_rate)}</dd></div>
          </dl>
          {portfolio.equity_curve.length > 1 ? (
            <EquityChart points={portfolio.equity_curve} />
          ) : (
            <div className="empty-state">La curva de patrimonio aparece después de dos análisis.</div>
          )}
        </article>

        <article className="panel">
          <div className="panel-heading">
            <h2>Distribución del capital</h2>
            <span className={`engine-state ${status.armed ? "bot-running" : ""}`}>
              {portfolio.halted ? "Detenido" : status.armed ? "En marcha" : "En pausa"}
            </span>
          </div>
          <div className="bars">
            {portfolio.exposure.map((entry) => (
              <div key={entry.group}>
                <div className="bar-label">
                  <span>{labels[entry.group]}</span>
                  <span>{percent.format(entry.used)} de {percent.format(entry.limit)}</span>
                </div>
                <Bar value={entry.used / entry.limit} />
              </div>
            ))}
            <div>
              <div className="bar-label">
                <span>Efectivo</span>
                <span>{percent.format(portfolio.cash / portfolio.equity)}, mínimo 20%</span>
              </div>
              <Bar value={portfolio.cash / portfolio.equity} mark={0.2} />
            </div>
          </div>
          {status.share !== null && (
            <ShareForm
              share={status.share}
              disabled={busy || status.armed || status.analyzing}
              onSave={(percent) => void act("share", { share_percent: percent })}
            />
          )}
          {status.guarding && !status.armed && (
            <p style={{ marginTop: 16 }}>No compra, pero sigue vigilando los stops y objetivos abiertos.</p>
          )}
          <small className="disclaimer">
            Datos: {status.credits_used} de {status.credits_limit} créditos de Twelve Data usados hoy.
            {status.alpaca_connected && !status.account_ready && " Identificando la cuenta de Alpaca…"}
            {!status.alpaca_connected && " Alpaca no está conectado: todas las órdenes se simulan aquí."}
          </small>
        </article>
      </section>

      {error && <div className="notice danger" role="alert">{error}</div>}
      {status.last_error && <div className="notice danger" role="alert">{status.last_error}</div>}
      {!status.data_configured && (
        <div className="notice warning" role="status">
          Falta la clave de datos. Agrega <code>TWELVE_DATA_API_KEY</code> en <code>backend/.env</code> y
          reinicia el backend.
        </div>
      )}
      {portfolio.halted && (
        <div className="notice danger" role="alert">
          <p>El motor se detuvo porque la cartera cayó 10% desde su pico. Revisa las operaciones antes de continuar.</p>
          <button
            className="secondary-button"
            style={{ marginTop: 10 }}
            disabled={busy || status.armed}
            onClick={() => {
              if (window.confirm("¿Confirmas que revisaste la caída? El pico se reinicia en el patrimonio actual y el motor queda en pausa."))
                void act("confirm-review", { confirmation: "REVIEWED" });
            }}
          >
            Confirmar revisión
          </button>
        </div>
      )}

      <section className="decisions-grid" id="decisiones">
        <article className="panel">
          <div className="panel-heading">
            <h2>Decisiones</h2>
            <span className="eyebrow">Compra desde {status.buy_score} puntos</span>
          </div>
          {decisions.length === 0 ? (
            <div className="empty-state">
              {status.analyzing
                ? "Descargando datos. El primer análisis de los 48 activos tarda unos minutos."
                : "Pulsa «Analizar sin operar» para ver las decisiones."}
            </div>
          ) : (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Activo</th><th>Acción</th><th>Puntuación</th><th className="number">Precio</th>
                    <th>Diario / 1 hora</th><th>Motivo</th>
                  </tr>
                </thead>
                <tbody>
                  {decisions.map((entry) => (
                    <tr key={entry.activo} className={entry === item ? "selected" : ""}>
                      <td>
                        <button
                          className="asset-button"
                          aria-pressed={entry === item}
                          onClick={() => setSelected(entry.activo)}
                        >
                          {entry.activo}
                        </button>
                      </td>
                      <td><span className={`action ${entry.accion.toLowerCase()}`}>{labels[entry.accion]}</span></td>
                      <td>
                        {entry.componentes ? (
                          <div className="score">
                            <span>{Math.round(entry.puntuacion)}</span>
                            <Bar value={entry.puntuacion / 100} mark={status.buy_score / 100} />
                          </div>
                        ) : "—"}
                      </td>
                      <td className="number">{price(entry.precio)}</td>
                      <td className="regime">
                        {entry.regimen_1d
                          ? `${labels[entry.regimen_1d]} / ${labels[entry.regimen_1h ?? ""]}`
                          : "—"}
                      </td>
                      <td>{entry.motivo}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {status.alerts.length > 0 && (
            <details className="disclaimer">
              <summary>Alertas del último análisis ({status.alerts.length})</summary>
              <ul>{status.alerts.map((alert) => <li key={alert}>{alert}</li>)}</ul>
            </details>
          )}
        </article>
        {item && <AssetDetail item={item} />}
      </section>

      <section className="two-columns" id="cartera">
        <article className="panel">
          <div className="panel-heading">
            <h2>Posiciones del motor</h2>
            <span className="count-badge">
              {portfolio.positions.length} abiertas
              {portfolio.pending.length > 0 && `, ${portfolio.pending.length} por confirmar`}
            </span>
          </div>
          {portfolio.positions.length === 0 ? (
            <div className="empty-state">Sin posiciones. Esperar también es una decisión válida.</div>
          ) : (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Activo</th><th className="number">Cantidad</th><th className="number">Entrada</th>
                    <th className="number">Precio</th><th className="number">Stop</th>
                    <th className="number">Objetivo</th><th className="number">Valor</th>
                    <th className="number">Resultado</th>
                  </tr>
                </thead>
                <tbody>
                  {portfolio.positions.map((position) => (
                    <tr key={position.symbol}>
                      <td><strong>{position.symbol}</strong></td>
                      <td className="number">{position.quantity.toLocaleString("es-US")}</td>
                      <td className="number">{price(position.entry)}</td>
                      <td className="number">{price(position.last_price)}</td>
                      <td className="number">{price(position.stop)}</td>
                      <td className="number">{price(position.target)}</td>
                      <td className="number">{money.format(position.value)}</td>
                      <td className={`number ${tone(position.pnl)}`}>{money.format(position.pnl)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {portfolio.trades.length > 0 && (
            <>
              <h3 style={{ marginTop: 24 }}>Resultado por estrategia</h3>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Estrategia</th><th className="number">Operaciones</th>
                      <th className="number">Ganadas</th><th className="number">Resultado neto</th>
                    </tr>
                  </thead>
                  <tbody>
                    {portfolio.strategies.map((row) => (
                      <tr key={row.strategy ?? "anteriores"}>
                        <td><strong>{row.strategy ? labels[row.strategy] : "Sin registrar"}</strong></td>
                        <td className="number">{row.trades}</td>
                        <td className="number">{row.won}</td>
                        <td className={`number ${tone(row.net_pnl)}`}>{money.format(row.net_pnl)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <h3 style={{ marginTop: 24 }}>Últimas operaciones cerradas</h3>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr><th>Activo</th><th>Cierre</th><th>Motivo</th><th className="number">Resultado neto</th></tr>
                  </thead>
                  <tbody>
                    {portfolio.trades.map((trade) => (
                      <tr key={`${trade.symbol}-${trade.closed_at}`}>
                        <td><strong>{trade.symbol}</strong></td>
                        <td>{new Date(trade.closed_at).toLocaleString("es")}</td>
                        <td>{trade.reason}</td>
                        <td className={`number ${tone(trade.net_pnl)}`}>{money.format(trade.net_pnl)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </article>
        <article className="panel">
          <h2>Requisitos para operar en real</h2>
          <ul className="checks">
            {checks.map(([key, text]) => (
              <li key={key}>
                <span>{text}</span>
                <span className={portfolio.real_checks[key] ? "positive" : "eyebrow"}>
                  {portfolio.real_checks[key] ? "Cumple" : "Pendiente"}
                </span>
              </li>
            ))}
          </ul>
          <small className="disclaimer">
            El modo real está bloqueado en el código. Cumplir estos requisitos no garantiza ganancias.
          </small>
        </article>
      </section>
    </>
  );
}
