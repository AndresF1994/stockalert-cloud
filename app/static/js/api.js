// StockAlert Cloud, F5-1: cliente de la API (mismo origen).
// - La sesión viaja en la cookie HttpOnly __Host-stockalert-sesion (el navegador
//   la envía; JavaScript nunca la lee).
// - En POST, PUT, PATCH y DELETE se envía X-CSRF-Token con el valor de la cookie
//   __Host-stockalert-csrf (C6).
// - Los errores se convierten en ErrorApi con la forma ErrorLeer
//   ({ codigo, mensaje, detalle }).
// - Ante un 401 se emite el evento "stockalert:sesion-invalida".
// - Nunca se guardan tokens en localStorage ni sessionStorage.

export const COOKIE_CSRF = "__Host-stockalert-csrf";
export const CABECERA_CSRF = "X-CSRF-Token";
export const EVENTO_SESION_INVALIDA = "stockalert:sesion-invalida";
const METODOS_SEGUROS = new Set(["GET", "HEAD", "OPTIONS"]);

export class ErrorApi extends Error {
  constructor(estado, codigo, mensaje, detalle = {}) {
    super(mensaje);
    this.name = "ErrorApi";
    this.estado = estado;
    this.codigo = codigo;
    this.detalle = detalle;
  }
}

export function leerCookie(nombre) {
  for (const parte of document.cookie.split(";")) {
    const [clave, ...resto] = parte.trim().split("=");
    if (clave === nombre) {
      try {
        return decodeURIComponent(resto.join("="));
      } catch {
        return null;
      }
    }
  }
  return null;
}

function esErrorLeer(datos) {
  return datos !== null && typeof datos === "object"
    && typeof datos.codigo === "string" && typeof datos.mensaje === "string";
}

async function leerJson(respuesta) {
  const tipo = respuesta.headers.get("Content-Type") || "";
  if (!tipo.includes("application/json")) return null;
  try {
    return await respuesta.json();
  } catch {
    return null;
  }
}

function aErrorApi(estado, datos) {
  if (esErrorLeer(datos)) {
    const detalle = datos.detalle && typeof datos.detalle === "object" ? datos.detalle : {};
    return new ErrorApi(estado, datos.codigo, datos.mensaje, detalle);
  }
  return new ErrorApi(estado, "ERROR_HTTP", `El servidor respondió con el estado ${estado}.`);
}

/**
 * Llama a la API. `ruta` debe ser una ruta absoluta del mismo origen ("/yo").
 * Devuelve el JSON de la respuesta (null si es 204) o lanza ErrorApi.
 */
export async function solicitar(metodo, ruta, { cuerpo, cabeceras = {} } = {}) {
  if (typeof ruta !== "string" || !ruta.startsWith("/") || ruta.startsWith("//")) {
    throw new TypeError("Solo se admiten rutas del mismo origen.");
  }
  const verbo = metodo.toUpperCase();
  const encabezados = new Headers(cabeceras);
  encabezados.set("Accept", "application/json");
  if (!METODOS_SEGUROS.has(verbo)) {
    const csrf = leerCookie(COOKIE_CSRF);
    if (csrf) encabezados.set(CABECERA_CSRF, csrf);
  }
  let body;
  if (cuerpo !== undefined) {
    encabezados.set("Content-Type", "application/json");
    body = JSON.stringify(cuerpo);
  }

  let respuesta;
  try {
    respuesta = await fetch(ruta, {
      method: verbo,
      headers: encabezados,
      body,
      mode: "same-origin",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
  } catch {
    throw new ErrorApi(0, "RED_NO_DISPONIBLE", "No se pudo contactar con el servidor.");
  }

  if (respuesta.status === 204) return null;
  const datos = await leerJson(respuesta);
  if (!respuesta.ok) {
    const error = aErrorApi(respuesta.status, datos);
    if (respuesta.status === 401) {
      document.dispatchEvent(new CustomEvent(EVENTO_SESION_INVALIDA, { detail: { codigo: error.codigo } }));
    }
    throw error;
  }
  return datos;
}

export const api = {
  get: (ruta, opciones) => solicitar("GET", ruta, opciones),
  post: (ruta, cuerpo, opciones = {}) => solicitar("POST", ruta, { ...opciones, cuerpo }),
  put: (ruta, cuerpo, opciones = {}) => solicitar("PUT", ruta, { ...opciones, cuerpo }),
  patch: (ruta, cuerpo, opciones = {}) => solicitar("PATCH", ruta, { ...opciones, cuerpo }),
  delete: (ruta, opciones) => solicitar("DELETE", ruta, opciones),
};
