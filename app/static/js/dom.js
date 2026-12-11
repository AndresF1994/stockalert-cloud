// StockAlert Cloud, F5-1: construcción segura del DOM.
// Todo texto se inserta como nodo de texto (nunca como HTML). Solo se admiten
// atributos de una lista cerrada; los manejadores en línea (on*) y los enlaces
// fuera del mismo origen se rechazan.

const ATRIBUTOS = new Set([
  "id", "class", "role", "href", "type", "name", "value", "for", "title", "lang", "hidden",
  "disabled", "tabindex", "colspan", "rowspan", "scope", "autocomplete", "inputmode",
  "placeholder", "required", "min", "max", "step", "maxlength", "alt", "width", "height",
  "pattern", "spellcheck", "autocapitalize", "minlength",
  "checked", "selected", "open", "rows", "list",
]);
const ATRIBUTO_ARIA_O_DATA = /^(aria|data)-[a-z][a-z0-9-]*$/;

function enlaceSeguro(valor) {
  // Solo anclas de la aplicación (#/...) o rutas del mismo origen (/...).
  return valor.startsWith("#") || (valor.startsWith("/") && !valor.startsWith("//"));
}

export function fijarAtributo(nodo, nombre, valor) {
  const clave = String(nombre).toLowerCase();
  if (!ATRIBUTOS.has(clave) && !ATRIBUTO_ARIA_O_DATA.test(clave)) {
    throw new TypeError(`Atributo no permitido: ${nombre}`);
  }
  if (valor === false || valor === null || valor === undefined) return;
  const texto = valor === true ? "" : String(valor);
  if (clave === "href" && !enlaceSeguro(texto)) {
    throw new TypeError("Enlace no permitido: solo rutas del mismo origen.");
  }
  nodo.setAttribute(clave, texto);
}

function aNodo(hijo) {
  if (hijo instanceof Node) return hijo;
  return document.createTextNode(String(hijo));
}

/**
 * Crea un elemento: el("p", { clase: "aviso", atributos: { role: "status" } }, "texto", otroNodo)
 */
export function el(etiqueta, opciones = {}, ...hijos) {
  const nodo = document.createElement(etiqueta);
  const { clase, atributos = {} } = opciones;
  if (clase) nodo.className = clase;
  for (const [nombre, valor] of Object.entries(atributos)) fijarAtributo(nodo, nombre, valor);
  for (const hijo of hijos.flat()) {
    if (hijo !== null && hijo !== undefined && hijo !== false) nodo.append(aNodo(hijo));
  }
  return nodo;
}

/** Sustituye todo el contenido de un contenedor. */
export function reemplazar(contenedor, ...nodos) {
  contenedor.replaceChildren(...nodos.flat().filter((n) => n !== null && n !== undefined).map(aNodo));
}

/** Fecha y hora legibles en la zona de la cadena (PN-06.P1). */
export function fechaHora(iso) {
  const fecha = new Date(iso);
  if (Number.isNaN(fecha.getTime())) return "—";
  return fecha.toLocaleString("es-CO", { timeZone: "America/Bogota", dateStyle: "medium", timeStyle: "short" });
}

/** Ejecuta una acción con el botón desactivado mientras dura. */
export async function conBotonOcupado(boton, accion) {
  boton.disabled = true;
  boton.setAttribute("aria-busy", "true");
  try {
    return await accion();
  } finally {
    boton.disabled = false;
    boton.removeAttribute("aria-busy");
  }
}

/** Fecha (AAAA-MM-DD) sin conversión de zona: los vencimientos son fechas de calendario. */
export function fecha(iso) {
  return /^\d{4}-\d{2}-\d{2}$/.test(String(iso)) ? String(iso).split("-").reverse().join("/") : "—";
}
