"use client";

import type { Protection } from "@/lib/api";

const FIELDS: { name: keyof Protection; label: string; min: number; max: number }[] = [
  { name: "max_loss", label: "Retirarse si pierde ($)", min: 20, max: 1000 },
  { name: "protect_from", label: "Cuidar la ganancia desde ($)", min: 20, max: 1000 },
  { name: "give_back_percent", label: "Cerrar si devuelve (%)", min: 5, max: 90 },
  {
    name: "max_losing_minutes",
    label: "Cerrar si pierde tras (minutos, 0 = nunca)",
    min: 0,
    max: 390,
  },
];

export function ProtectionForm({
  protection,
  disabled,
  onSave,
}: {
  protection: Protection;
  disabled: boolean;
  onSave: (protection: Protection) => void;
}) {
  return (
    <form
      className="protection"
      aria-label="Números del modo Protegido"
      onSubmit={(event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        onSave(
          Object.fromEntries(
            FIELDS.map(({ name }) => [name, Number(data.get(name))]),
          ) as Protection,
        );
      }}
    >
      {FIELDS.map((field) => (
        <label key={field.name}>
          {field.label}
          <input
            type="number"
            name={field.name}
            min={field.min}
            max={field.max}
            step={1}
            required
            disabled={disabled}
            defaultValue={protection[field.name]}
          />
        </label>
      ))}
      <button type="submit" disabled={disabled}>
        Guardar números
      </button>
    </form>
  );
}
