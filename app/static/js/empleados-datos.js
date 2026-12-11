// StockAlert Cloud, F5-6: administración de empleados (sin DOM).
// El navegador solo habla con el servicio público (`/administracion/empleados`),
// que reenvía al servicio privado C9; nunca llama a Identity Platform para
// gestionar cuentas. El correo solo viaja en la creación y no se guarda.
import { ROLES } from "./estado.js";
import { ErrorValidacion } from "./movimientos-datos.js";

export const METODOS_VERIFICACION = Object.freeze([
  { valor: "PRESENCIAL", texto: "Presencial" },
  { valor: "VIDEOLLAMADA_CON_DOCUMENTO", texto: "Videollamada con documento" },
]);

const CORREO = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

function asignacion(rol, sede) {
  if (rol !== ROLES.ADMINISTRADOR && rol !== ROLES.OPERADOR) throw new ErrorValidacion("Elige un rol.");
  if (rol === ROLES.ADMINISTRADOR) return { rol, sede_id: null };
  const t = String(sede ?? "").trim();
  if (!/^\d+$/.test(t) || Number(t) < 1) throw new ErrorValidacion("Un operador debe tener exactamente una sede.");
  return { rol, sede_id: Number(t) };
}

export function construirEmpleado({ email, nombre_visible: nombre, rol, sede_id: sede }) {
  const correo = String(email ?? "").trim();
  const visible = String(nombre ?? "").trim();
  if (correo.length < 3 || correo.length > 254 || !CORREO.test(correo)) throw new ErrorValidacion("Correo no válido.");
  if (!visible || visible.length > 120) throw new ErrorValidacion("Nombre visible: entre 1 y 120 caracteres.");
  return { email: correo, nombre_visible: visible, ...asignacion(rol, sede) };
}

export function construirAsignacion({ rol, sede_id: sede }) {
  return asignacion(rol, sede);
}

/** RecuperacionTotp: constancia de una verificación fuera de banda, sin datos personales. */
export function construirRecuperacion({ metodo, referencia }) {
  if (!METODOS_VERIFICACION.some((m) => m.valor === metodo)) throw new ErrorValidacion("Elige el método de verificación.");
  const ref = String(referencia ?? "").trim();
  if (!ref || ref.length > 120) throw new ErrorValidacion("Referencia de la verificación: entre 1 y 120 caracteres.");
  return { metodo, referencia: ref };
}

/** Acciones que la interfaz OFRECE (el servicio privado vuelve a decidir). */
export function accionesPara(actual, empleado) {
  const propia = actual !== null && actual !== undefined && actual.usuario_id === empleado.id;
  return {
    propia,
    cambiarRol: !propia && empleado.activo,
    // Si una desactivación quedó sin sincronizar con Identity Platform (503
    // IDENTIDAD_NO_SINCRONIZADA), el empleado ya figura inactivo: repetirla es
    // el reintento idempotente que completa la sincronización.
    desactivar: !propia,
    activar: !propia && !empleado.activo,
    recuperarTotp: !propia && empleado.activo,
  };
}

const MENSAJES = Object.freeze({
  ULTIMO_ADMINISTRADOR: "No se puede: es el último administrador activo.",
  OPERACION_SOBRE_SI_MISMO: "No puedes aplicar esta operación sobre tu propia cuenta.",
  IDENTIDAD_EXISTENTE: "Ya existe una cuenta con ese correo en Identity Platform.",
  IDENTIDAD_INCONSISTENTE: "La cuenta de Identity Platform no coincide con el registro: revísala antes de continuar.",
  IDENTIDAD_NO_SINCRONIZADA: "El cambio no quedó sincronizado con Identity Platform. El acceso sigue bloqueado; "
    + "consulta el listado y repite la operación cuando el servicio responda.",
  IDENTIDAD_NO_DISPONIBLE: "Identity Platform no está disponible; no se aplicó el cambio. Inténtalo más tarde.",
  ADMINISTRACION_NO_DISPONIBLE: "El servicio de administración no está disponible. Inténtalo más tarde.",
});

/** Error con un texto comprensible, conservando estado y código (401 sigue llevando al acceso). */
export function traducirError(error) {
  const texto = error && MENSAJES[error.codigo];
  if (!texto) return error;
  return Object.assign(new Error(`${texto} (${error.codigo})`), { estado: error.estado, codigo: error.codigo });
}
