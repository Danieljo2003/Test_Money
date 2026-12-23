import type { Mode } from "@/lib/api";

const LIMITS =
  "si pierde 3% en el día, 6% en la semana o 25% desde su punto más alto.";

export function Rules({ mode }: { mode: Mode }) {
  const isTrend = mode === "trend";
  return (
    <section className="panel rules">
      <div className="panel-head">
        <h2>Cómo opera el modo {isTrend ? "Tendencia" : "Sube o baja"}</h2>
      </div>
      {isTrend ? (
        <ul>
          <li>
            <strong>Compra</strong> cuando una vela de 5 minutos cierra sobre el máximo de 20
            sesiones y el precio está sobre su promedio de 50 días.
          </li>
          <li>
            <strong>Vende</strong> cuando una vela cierra bajo el mínimo de 10 sesiones o toca el
            stop, que queda guardado en Alpaca.
          </li>
          <li>
            <strong>Deja de comprar</strong> {LIMITS}
          </li>
        </ul>
      ) : (
        <ul>
          <li>
            <strong>Apuesta a que sube</strong> cuando una acción sube más que su movimiento diario
            normal, y <strong>a que baja</strong> cuando baja más que eso.
          </li>
          <li>
            <strong>Cierra</strong> al llegar al objetivo o al stop, si cruza el promedio del día o
            antes de que cierre el mercado. El objetivo es el doble del stop.
          </li>
          <li>
            <strong>Deja de operar</strong> al llegar a 10 operaciones en el día o {LIMITS}
          </li>
        </ul>
      )}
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
            <tr>
              <td>Tendencia</td>
              <td className="right">14.4%</td>
              <td className="right">22.3%</td>
              <td className="right">37</td>
            </tr>
            <tr>
              <td>Sube o baja</td>
              <td className="right">-1.5%</td>
              <td className="right">10.7%</td>
              <td className="right">668</td>
            </tr>
            <tr>
              <td>Comprar SPY y esperar</td>
              <td className="right">16.9%</td>
              <td className="right">18.7%</td>
              <td className="right">1</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p className="muted">
        Con costos incluidos. Son datos pasados y no aseguran ganancias.
        {!isTrend &&
          " Este modo pierde en la simulación: úsalo para ver operaciones más seguido, no para ganar más."}
      </p>
    </section>
  );
}
