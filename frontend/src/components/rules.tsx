import type { Mode } from "@/lib/api";

const TITLES: Record<Mode, string> = {
  trend: "Tendencia",
  long_short: "Sube o baja",
  candles: "Velas",
};

const RULES: Record<Mode, { title: string; text: string }[]> = {
  trend: [
    {
      title: "Compra",
      text: "cuando una vela de 5 minutos cierra sobre el máximo de 20 sesiones y el precio está sobre su promedio de 50 días.",
    },
    {
      title: "Vende",
      text: "cuando una vela cierra bajo el mínimo de 10 sesiones o toca el stop, que queda guardado en Alpaca.",
    },
    {
      title: "Deja de comprar",
      text: "si pierde 3% en el día, 6% en la semana o 25% desde su punto más alto.",
    },
  ],
  long_short: [
    {
      title: "Abre",
      text: "a favor de una acción que sube o baja más que su movimiento diario normal.",
    },
    {
      title: "Cierra",
      text: "al llegar al objetivo o al stop, si cruza el promedio del día o antes de que cierre el mercado. El objetivo es el doble del stop.",
    },
    {
      title: "Deja de operar",
      text: "al llegar a 10 operaciones en el día, o si pierde 3% en el día, 6% en la semana o 25% desde su punto más alto.",
    },
  ],
  candles: [
    {
      title: "Lee",
      text: "envolventes, martillos, estrellas, tres velas seguidas, velas de cuerpo completo y rupturas de vela interior.",
    },
    {
      title: "Abre",
      text: "al alza si el patrón es alcista y el precio está sobre el promedio del día, y a la baja en el caso contrario. Además, la última vela del Nasdaq (QQQ) debe ir en la misma dirección.",
    },
    {
      title: "Cierra",
      text: "al llegar al objetivo o al stop, o antes de que cierre el mercado. El objetivo es el doble del stop.",
    },
    {
      title: "Deja de operar",
      text: "al llegar a 15 operaciones en el día, o si pierde 3% en el día, 6% en la semana o 35% desde su punto más alto.",
    },
  ],
};

const SIMULATION = [
  { name: "Tendencia", yearly: "14.7%", drawdown: "22.7%", trades: "37" },
  { name: "Sube o baja", yearly: "-1.6%", drawdown: "10.5%", trades: "666" },
  { name: "Velas", yearly: "4.8%", drawdown: "13.7%", trades: "1,617" },
  { name: "Comprar SPY y esperar", yearly: "16.9%", drawdown: "18.7%", trades: "1" },
];

const WARNINGS: Record<Mode, string> = {
  trend: "",
  long_short:
    " Este modo pierde en la simulación: úsalo para ver operaciones más seguido, no para ganar más.",
  candles:
    " Este modo gana poco y depende de los costos: si son 50% mayores que los estimados, casi empata. En 2017-2021 llegó a caer 24.8%.",
};

export function Rules({ mode }: { mode: Mode }) {
  return (
    <section className="panel rules">
      <div className="panel-head">
        <h2>Cómo opera el modo {TITLES[mode]}</h2>
      </div>
      <ul>
        {RULES[mode].map((rule) => (
          <li key={rule.title}>
            <strong>{rule.title}</strong> {rule.text}
          </li>
        ))}
      </ul>
      <h3>Simulación de 2024 a 2026</h3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Modo</th>
              <th className="right">Al año</th>
              <th className="right">Peor caída</th>
              <th className="right">Operaciones al año</th>
            </tr>
          </thead>
          <tbody>
            {SIMULATION.map((row) => (
              <tr key={row.name}>
                <td>{row.name}</td>
                <td className="right">{row.yearly}</td>
                <td className="right">{row.drawdown}</td>
                <td className="right">{row.trades}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted">
        Con costos incluidos. Son datos pasados y no aseguran ganancias.
        {WARNINGS[mode]}
      </p>
    </section>
  );
}
