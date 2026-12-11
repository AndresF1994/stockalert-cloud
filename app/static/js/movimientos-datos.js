// StockAlert Cloud, F5-3: construcción y validación de los cuerpos de
// EntradaCrear, SalidaCrear, AjusteCrear y BloqueoCrear (app/schemas/inventario.py).
// Solo adelanta al usuario las validaciones de formato del esquema; las reglas
// de negocio (FEFO, reservas, vencimiento, permisos) las aplica el backend.

// PN-08 (APROBADO): lista cerrada de motivos (tabla motivo_ajuste). La API no
// expone un endpoint para listarlos; una prueba exige que coincidan con la BD.
export const MOTIVOS_AJUSTE = Object.freeze([
  { codigo: "CONTEO_FISICO", descripcion: "Conteo físico", requiereObservacion: false },
  { codigo: "DANO_ROTURA", descripcion: "Daño o rotura", requiereObservacion: false },
  { codigo: "VENCIMIENTO_DESTRUCCION", descripcion: "Vencimiento o destrucción", requiereObservacion: false },
  { codigo: "ERROR_REGISTRO", descripcion: "Error de registro", requiereObservacion: false },
  { codigo: "OTRO", descripcion: "Otro (observación obligatoria)", requiereObservacion: true },
]);

const MAX_CANTIDAD = 1_000_000;
const MAX_LINEAS = 100;

export class ErrorValidacion extends Error {
  constructor(mensaje) {
    super(mensaje);
    this.name = "ErrorValidacion";
    this.codigo = "VALIDACION";
  }
}

function texto(valor, nombre, { max = 200, opcional = false } = {}) {
  const limpio = String(valor ?? "").trim();
  if (!limpio) {
    if (opcional) return null;
    throw new ErrorValidacion(`${nombre}: obligatorio.`);
  }
  if (limpio.length > max) throw new ErrorValidacion(`${nombre}: máximo ${max} caracteres.`);
  return limpio;
}

function entero(valor, nombre, { min = 1, max = MAX_CANTIDAD } = {}) {
  const textoValor = String(valor ?? "").trim();
  if (!/^-?\d+$/.test(textoValor)) throw new ErrorValidacion(`${nombre}: debe ser un número entero.`);
  const numero = Number(textoValor);
  if (numero < min || numero > max) throw new ErrorValidacion(`${nombre}: debe estar entre ${min} y ${max}.`);
  return numero;
}

function fechaIso(valor, nombre) {
  const limpio = String(valor ?? "").trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(limpio) || Number.isNaN(Date.parse(`${limpio}T00:00:00Z`))) {
    throw new ErrorValidacion(`${nombre}: fecha completa obligatoria (PN-06).`);
  }
  return limpio;
}

function lineas(lista) {
  if (!Array.isArray(lista) || lista.length === 0) throw new ErrorValidacion("Añade al menos una línea.");
  if (lista.length > MAX_LINEAS) throw new ErrorValidacion(`Máximo ${MAX_LINEAS} líneas.`);
  return lista;
}

export function construirEntrada(lineasEntrada, observacion) {
  const cuerpo = {
    lineas: lineas(lineasEntrada).map((l, i) => ({
      presentacion_id: entero(l.presentacion_id, `Línea ${i + 1}, presentación`, { max: Number.MAX_SAFE_INTEGER }),
      fabricante_id: entero(l.fabricante_id, `Línea ${i + 1}, fabricante`, { max: Number.MAX_SAFE_INTEGER }),
      numero_lote: texto(l.numero_lote, `Línea ${i + 1}, número de lote`),
      fecha_vencimiento: fechaIso(l.fecha_vencimiento, `Línea ${i + 1}, vencimiento`),
      cantidad: entero(l.cantidad, `Línea ${i + 1}, cantidad`),
    })),
    observacion: texto(observacion, "Observación", { max: 1000, opcional: true }),
  };
  const claves = cuerpo.lineas.map((l) => `${l.presentacion_id}|${l.fabricante_id}|${l.numero_lote}`);
  if (new Set(claves).size !== claves.length) throw new ErrorValidacion("Un mismo lote no puede repetirse en la entrada.");
  return cuerpo;
}

export function construirSalida(lineasSalida, observacion) {
  const cuerpo = {
    lineas: lineas(lineasSalida).map((l, i) => ({
      lote_id: entero(l.lote_id, `Línea ${i + 1}, lote`, { max: Number.MAX_SAFE_INTEGER }),
      cantidad: entero(l.cantidad, `Línea ${i + 1}, cantidad`),
    })),
    observacion: texto(observacion, "Observación", { max: 1000, opcional: true }),
  };
  if (new Set(cuerpo.lineas.map((l) => l.lote_id)).size !== cuerpo.lineas.length) {
    throw new ErrorValidacion("Un mismo lote no puede repetirse en la salida.");
  }
  return cuerpo;
}

/** `reservas`: texto con identificadores separados por comas (solo ajustes negativos, PN-08). */
export function construirAjuste({ lote_id: loteId, cantidad, motivo_codigo: motivoCodigo, observacion, reservas }) {
  const variacion = entero(cantidad, "Cantidad", { min: -MAX_CANTIDAD, max: MAX_CANTIDAD });
  if (variacion === 0) throw new ErrorValidacion("La cantidad del ajuste no puede ser cero.");
  const motivo = MOTIVOS_AJUSTE.find((m) => m.codigo === motivoCodigo);
  if (!motivo) throw new ErrorValidacion("Selecciona un motivo de la lista.");
  const obs = texto(observacion, "Observación", { max: 1000, opcional: true });
  if (motivo.requiereObservacion && !obs) throw new ErrorValidacion("El motivo seleccionado exige una observación.");
  const ids = String(reservas ?? "").split(",").map((r) => r.trim()).filter(Boolean)
    .map((r) => entero(r, "Reserva", { max: Number.MAX_SAFE_INTEGER }));
  if (ids.length && variacion > 0) throw new ErrorValidacion("Solo un ajuste negativo puede liberar reservas.");
  if (new Set(ids).size !== ids.length) throw new ErrorValidacion("Reservas repetidas en el ajuste.");
  if (ids.length > MAX_LINEAS) throw new ErrorValidacion(`Máximo ${MAX_LINEAS} reservas.`);
  return {
    lote_id: entero(loteId, "Lote", { max: Number.MAX_SAFE_INTEGER }),
    cantidad: variacion,
    motivo_codigo: motivo.codigo,
    observacion: obs,
    reservas_a_cancelar: ids,
  };
}

export function construirBloqueo(motivo) {
  return { motivo: texto(motivo, "Motivo") };
}
