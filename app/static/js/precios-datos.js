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
