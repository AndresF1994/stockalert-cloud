// StockAlert Cloud, F5-5: presentación de alertas y validación de umbrales (sin DOM).
// Alertas solo dentro de la aplicación (PN-10); sin cierre manual (no hay regla aprobada).
import { ErrorValidacion } from "./movimientos-datos.js";

export const TIPOS_ALERTA = Object.freeze([
  { valor: "STOCK_MINIMO", texto: "Stock mínimo" }, { valor: "VENCIMIENTO", texto: "Vencimiento" },
]);
export const ESTADOS_ALERTA = Object.freeze([
  { valor: "ABIERTA", texto: "Abierta" }, { valor: "CERRADA", texto: "Cerrada" },
]);

const numero = (v) => (Number.isInteger(v) ? String(v) : "?");

/** Resumen legible del `detalle` registrado por el backend (no se recalcula nada). */
export function resumenAlerta(alerta) {
  const d = alerta.detalle ?? {};
  if (alerta.tipo === "STOCK_MINIMO") {
    return `Disponible para venta ${numero(d.disponible)} ≤ mínimo ${numero(d.minimo)}`;
  }
  if (alerta.tipo === "VENCIMIENTO") {
    const dias = Number.isInteger(d.dias_restantes)
      ? (d.dias_restantes < 0 ? "vencido" : `${d.dias_restantes} días restantes`) : "";
    return `Vence ${d.fecha_vencimiento ?? "?"} (${dias}); ${numero(d.cantidad_fisica)} unidades físicas`;
  }
  return alerta.tipo;
}

/** Cuerpo de UmbralFijar: entero 0..1.000.000 (estricto). */
export function construirUmbral(texto) {
  const t = String(texto ?? "").trim();
  if (!/^\d+$/.test(t) || Number(t) > 1_000_000) {
    throw new ErrorValidacion("Cantidad mínima: entero entre 0 y 1.000.000.");
  }
  return { cantidad_minima: Number(t) };
}

export const TEXTO_RESULTADO_ALERTA = Object.freeze({
  ABIERTA: "se abrió una alerta de stock mínimo",
  CERRADA: "se cerró la alerta de stock mínimo",
  SIN_CAMBIO: "la alerta no cambió",
});
