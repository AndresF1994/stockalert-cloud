// StockAlert Cloud, F5-4: reglas de presentación de reservas (sin DOM).
// Solo deciden qué acciones se OFRECEN; el backend aplica D1–D5 y PN-01.
import { ROLES } from "./estado.js";
import { ErrorValidacion } from "./movimientos-datos.js";

export const ESTADOS_RESERVA = Object.freeze(["ACTIVA", "COMPLETADA", "CANCELADA", "EXPIRADA"]);

const esOperador = (u) => u !== null && u !== undefined && u.rol === ROLES.OPERADOR;

/** D2: solo un operador crea reservas, desde su sede y sobre otra sede. */
export function puedeCrear(usuario) {
  return esOperador(usuario) && usuario.sede_id !== null;
}

/** PN-01 / D3: entrega solo un operador de la sede de recogida, con la reserva ACTIVA. */
export function puedeEntregar(usuario, reserva) {
  return esOperador(usuario) && reserva.estado === "ACTIVA" && usuario.sede_id === reserva.sede_recogida_id;
}

/** D3: cancela un operador de la sede solicitante o de recogida, con la reserva ACTIVA. */
export function puedeCancelar(usuario, reserva) {
  return esOperador(usuario) && reserva.estado === "ACTIVA"
    && [reserva.sede_solicitante_id, reserva.sede_recogida_id].includes(usuario.sede_id);
}

export function construirReserva(usuario, { sede_recogida_id: recogida, presentacion_id: presentacion, cantidad }) {
  const entero = (v, nombre, max) => {
    const t = String(v ?? "").trim();
    if (!/^\d+$/.test(t) || Number(t) < 1 || Number(t) > max) throw new ErrorValidacion(`${nombre}: valor no válido.`);
    return Number(t);
  };
  const cuerpo = {
    sede_recogida_id: entero(recogida, "Sede de recogida", Number.MAX_SAFE_INTEGER),
    presentacion_id: entero(presentacion, "Presentación", Number.MAX_SAFE_INTEGER),
    cantidad: entero(cantidad, "Cantidad", 1_000_000),
  };
  if (cuerpo.sede_recogida_id === usuario.sede_id) {
    throw new ErrorValidacion("La reserva se hace sobre otra sede: en la propia sede se vende directamente.");
  }
  return cuerpo;
}

/** Búsqueda: un número es un ID; cualquier otro texto, un código (sin distinguir mayúsculas). */
export function rutaBusqueda(texto) {
  const t = String(texto ?? "").trim();
  if (!t) throw new ErrorValidacion("Indica un código o un número de reserva.");
  if (/^\d+$/.test(t)) return `/reservas/${Number(t)}`;
  if (t.length > 20) throw new ErrorValidacion("El código tiene como máximo 20 caracteres.");
  return `/reservas/codigo/${encodeURIComponent(t.toUpperCase())}`;
}
