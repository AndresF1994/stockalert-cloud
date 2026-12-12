// StockAlert Cloud: validación y formato de precios de venta (sin DOM).
// Precio único por presentación para toda la cadena, en pesos colombianos enteros.
import { ErrorValidacion } from "./movimientos-datos.js";

export const PRECIO_MAXIMO_COP = 100_000_000;

/** Cuerpo de PrecioFijar: entero 1..100.000.000 (estricto, sin decimales ni separadores). */
export function construirPrecio(texto) {
  const t = String(texto ?? "").trim();
  if (!/^\d+$/.test(t) || Number(t) < 1 || Number(t) > PRECIO_MAXIMO_COP) {
    throw new ErrorValidacion("Precio: entero en pesos entre 1 y 100.000.000, sin puntos ni decimales.");
  }
  return { precio_cop: Number(t) };
}

const FORMATO_COP = new Intl.NumberFormat("es-CO", { style: "currency", currency: "COP", maximumFractionDigits: 0 });

/** Precio en pesos para mostrar (no se recalcula nada: es el valor del backend). */
export function formatearPrecio(valor) {
  return Number.isInteger(valor) ? FORMATO_COP.format(valor) : "—";
}

// Comparación con la competencia (la calcula el backend con los precios que
// extrae el Job de IA; aquí solo se presenta).

/** Diferencia frente al menor precio de la competencia, p. ej. "+12,5 %" o "−3 %". */
export function formatearDiferencia(competencia) {
  if (!competencia || typeof competencia.diferencia_pct !== "number") return "—";
  const d = competencia.diferencia_pct;
  const signo = d > 0 ? "+" : d < 0 ? "−" : "";
  return `${signo}${Math.abs(d).toLocaleString("es-CO", { maximumFractionDigits: 1 })} %`;
}

/** Texto de la columna de competencia: "$ 4.200 (farmademo-express)". */
export function textoCompetencia(competencia) {
  if (!competencia) return "Sin datos";
  return `${formatearPrecio(competencia.precio_cop)} (${competencia.competidor})`;
}

/** Mensaje al guardar: incluye la alerta si el precio supera a la competencia. */
export function mensajePrecioGuardado(r) {
  const base = `Precio guardado: ${formatearPrecio(r.precio_cop)}.`;
  const c = r.competencia;
  if (!c) return `${base} Aún no hay precios de la competencia para esta presentación.`;
  if (c.alerta) {
    return `${base} ⚠ ALERTA: tu precio está ${formatearDiferencia(c)} por encima de ${c.competidor} `
      + `(${formatearPrecio(c.precio_cop)}).`;
  }
  return `${base} Sin alerta: diferencia con ${c.competidor} de ${formatearDiferencia(c)}.`;
}
