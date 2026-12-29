import type { Mode, Protection } from "@/lib/api";

const TITLES: Record<Mode, string> = {
  trend: "Tendencia",
  test1: "Test 1",
  test2: "Test 2",
  long_short: "Sube o baja",
  candles: "Velas",
  protected: "Protegido",
};

type Rule = { title: string; text: string };

const RULES: Record<Exclude<Mode, "protected">, Rule[]> = {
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
  test1: [
    {
      title: "Compra",
      text: "usa exactamente las mismas entradas de ruptura que Tendencia.",
    },
    {
      title: "Vende",
      text: "toda la posición al llegar a +1% o al caer a -1% desde la entrada. El stop queda en Alpaca; el objetivo necesita el bot encendido.",
    },
    {
      title: "Posiciones abiertas",
      text: "al seleccionar el perfil en pausa, aplica estos niveles a las posiciones largas de ruptura que el bot ya gestiona; al iniciar, actualiza sus stops.",
    },
  ],
  test2: [
    {
      title: "Compra",
      text: "usa exactamente las mismas entradas de ruptura que Tendencia.",
    },
    {
      title: "Protege",
      text: "mantiene un stop inicial de -1%. Al llegar a +1%, lo sigue a 0.5% debajo del máximo registrado y vende si el precio retrocede hasta ese nivel.",
    },
    {
      title: "Vigilancia",
      text: "el stop actualizado queda en Alpaca; el trailing solo se actualiza mientras el bot está encendido. Se aplica también a posiciones largas de ruptura que ya gestiona.",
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

function protectedRules(protection: Protection): Rule[] {
  return [
    {
      title: "Abre",
      text: "con las mismas señales de Velas: un patrón a favor del promedio del día y del Nasdaq (QQQ).",
    },
    {
      title: "Se retira",
      text: `si la operación pierde $${protection.max_loss}, o antes si el stop del patrón está más cerca. Ese stop queda guardado en Alpaca.`,
    },
    {
      title: "Cuida la ganancia",
      text: `desde que llega a $${protection.protect_from}: si después devuelve ${protection.give_back_percent}% de lo mejor que tuvo, cierra. También cierra al llegar al objetivo de Velas.`,
    },
    {
      title: "Por tiempo",
      text: protection.max_losing_minutes
        ? `cierra si a los ${protection.max_losing_minutes} minutos sigue perdiendo, y cierra todo antes del fin de la sesión.`
        : "solo cierra todo antes del fin de la sesión.",
    },
    {
      title: "Busca otra",
      text: "apenas se cierra una operación: revisa todas las acciones sin esperar la próxima vela.",
    },
    {
      title: "Deja de operar",
      text: "al llegar a 15 operaciones en el día, o si pierde 3% en el día, 6% en la semana o 35% desde su punto más alto.",
    },
  ];
}

const SIMULATION = [
  { name: "Tendencia", yearly: "14.7%", drawdown: "22.7%", trades: "37" },
  { name: "Sube o baja", yearly: "-1.6%", drawdown: "10.5%", trades: "666" },
  { name: "Velas", yearly: "4.8%", drawdown: "13.7%", trades: "1,617" },
  { name: "Protegido", yearly: "-23.0%", drawdown: "55%", trades: "3,765" },
  { name: "Comprar SPY y esperar", yearly: "16.9%", drawdown: "18.7%", trades: "1" },
];

const WARNINGS: Record<Mode, string> = {
  trend: "",
  test1:
    " Test 1 aún no tiene backtest ni evidencia de rentabilidad. El objetivo se vigila con el backend encendido; Paper no garantiza resultados equivalentes en real.",
  test2:
    " Test 2 aún no tiene backtest ni evidencia de rentabilidad. El trailing deja de avanzar si el backend se apaga; el último stop confirmado permanece en Alpaca.",
  long_short:
    " Este modo pierde en la simulación: úsalo para ver operaciones más seguido, no para ganar más.",
  candles:
    " Este modo gana poco y depende de los costos: si son 50% mayores que los estimados, casi empata. En 2017-2021 llegó a caer 24.8%.",
  protected:
    " Este modo pierde en la simulación. La tabla usa $100, $100, 20% y 60 minutos: abre unas 15 operaciones al día y los costos superan lo que gana. Ninguna de las 320 combinaciones de números probadas superó a Velas en los tres periodos. La más pareja fue $400, $300, 70% y 0 minutos, con 4.6% al año.",
};

export function Rules({ mode, protection }: { mode: Mode; protection?: Protection }) {
  const rules =
    mode !== "protected" ? RULES[mode] : protection ? protectedRules(protection) : [];
  return (
    <section className="panel rules">
      <div className="panel-head">
        <h2>Cómo opera el modo {TITLES[mode]}</h2>
      </div>
      <ul>
        {rules.map((rule) => (
          <li key={rule.title}>
            <strong>{rule.title}</strong> {rule.text}
          </li>
        ))}
      </ul>
      <h3>
        {mode === "test1" || mode === "test2"
          ? "Referencia Tendencia (los perfiles Test no están simulados)"
          : "Simulación de 2024 a 2026"}
      </h3>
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
