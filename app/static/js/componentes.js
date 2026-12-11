// StockAlert Cloud, F5-3: componentes de interfaz reutilizables.
import { api } from "./api.js";
import { conBotonOcupado, el, reemplazar } from "./dom.js";
import { esAdministrador, usuarioActual } from "./estado.js";

export function aviso(texto, tipo = "info") {
  if (!texto) return null;
  const error = tipo === "error";
  return el("p", { clase: error ? "aviso aviso--error" : "aviso", atributos: { role: error ? "alert" : "status" } }, texto);
}

/** Mensaje comprensible: ErrorLeer del backend o error de validación local. */
export function textoError(error) {
  if (error && typeof error.message === "string" && error.message) return error.message;
  return "No se pudo completar la operación.";
}

export function mostrarError(zona, error) {
  reemplazar(zona, aviso(textoError(error), "error"));
}

export function campo(id, etiqueta, control, ayuda) {
  control.id = id;
  if (!control.name) control.name = id;
  return el("div", { clase: "campo" }, el("label", { atributos: { for: id } }, etiqueta), control,
    ayuda ? el("small", { clase: "etiqueta" }, ayuda) : null);
}

export function entrada(atributos = {}) {
  return el("input", { atributos: { type: "text", ...atributos } });
}

/** opciones: [{ valor, texto }]. */
export function selector(opciones, { vacio = null, valor = null, requerido = false } = {}) {
  const nodo = el("select", { atributos: { required: requerido } },
    vacio === null ? null : el("option", { atributos: { value: "" } }, vacio),
    opciones.map((o) => el("option", { atributos: { value: String(o.valor), selected: String(o.valor) === String(valor) } },
      o.texto)));
  return nodo;
}

/** columnas: [{ titulo, valor: (fila) => Node|string }]. */
export function tabla({ titulo, columnas, filas, vacio = "Sin resultados." }) {
  if (!filas.length) return aviso(vacio);
  return el("div", { clase: "tabla-adaptable" }, el("table", {},
    el("caption", {}, titulo),
    el("thead", {}, el("tr", {}, columnas.map((c) => el("th", { atributos: { scope: "col" } }, c.titulo)))),
    el("tbody", {}, filas.map((f) => el("tr", {}, columnas.map((c) =>
      el("td", { atributos: { "data-titulo": c.titulo } }, c.valor(f))))))));
}

export function boton(texto, alPulsar, { secundario = false, tipo = "button" } = {}) {
  const nodo = el("button", { clase: secundario ? "boton boton--secundario" : "boton", atributos: { type: tipo } }, texto);
  if (alPulsar) nodo.addEventListener("click", () => conBotonOcupado(nodo, alPulsar));
  return nodo;
}

/**
 * Resultado de `registrar` (escritura.js): confirmación y, si la recarga falló,
 * aviso con un botón que reintenta SOLO la recarga (sin repetir la escritura).
 */
export function mostrarResultado(zona, resultado) {
  if (typeof resultado === "string") {
    reemplazar(zona, aviso(resultado));
    return;
  }
  const advertencia = (error) => aviso(`La operación quedó registrada, pero no se pudieron actualizar los datos `
    + `(${textoError(error)}). No la repitas: usa «Actualizar datos».`, "error");
  const zonaAdvertencia = el("div", {}, advertencia(resultado.errorActualizacion));
  const actualizar = boton("Actualizar datos", async () => {
    try {
      await resultado.reintentar();
      reemplazar(zona, aviso(resultado.mensaje));
    } catch (error) {
      reemplazar(zonaAdvertencia, advertencia(error));
    }
  }, { secundario: true });
  reemplazar(zona, aviso(resultado.mensaje), zonaAdvertencia, actualizar);
}

/**
 * Formulario con zona de error, botón ocupado durante el envío y confirmación
 * opcional (`confirmar(form)` devuelve el texto a confirmar o null).
 */
export function formulario({ titulo, campos, textoBoton, alEnviar, confirmar = null, extra = [] }) {
  const enviar = el("button", { clase: "boton", atributos: { type: "submit" } }, textoBoton);
  const zona = el("div", { atributos: { "aria-live": "polite" } });
  const form = el("form", { clase: "tarjeta formulario" }, el("h2", {}, titulo), zona, ...campos,
    el("div", { clase: "acciones" }, enviar, ...extra));
  form.addEventListener("submit", async (evento) => {
    evento.preventDefault();
    if (enviar.disabled) return;
    reemplazar(zona);
    try {
      await conBotonOcupado(enviar, async () => {
        const pregunta = confirmar ? confirmar(form) : null;
        if (pregunta && !window.confirm(pregunta)) return;
        const exito = await alEnviar(form);
        if (exito) mostrarResultado(zona, exito);
      });
    } catch (error) {
      if (error && error.estado === 401) return; // main.js vuelve al acceso
      mostrarError(zona, error);
    }
  });
  return form;
}

export function valor(form, nombre) {
  const control = form.elements.namedItem(nombre);
  return control ? control.value : "";
}

/** Sedes cuya información administrativa puede consultar el actor (C1). */
export async function sedesPermitidas() {
  if (esAdministrador()) return api.get("/sedes");
  return [await api.get(`/sedes/${Number(usuarioActual().sede_id)}`)];
}

/** Selector de sede: el administrador elige; el operador solo ve la suya. */
export function selectorSede(sedes, sedeId, alCambiar) {
  if (!esAdministrador()) {
    return el("p", { clase: "etiqueta" }, `Sede: ${sedes[0]?.nombre ?? usuarioActual().sede_id}`);
  }
  const control = selector(sedes.map((s) => ({ valor: s.id, texto: `${s.nombre}${s.activa ? "" : " (inactiva)"}` })),
    { valor: sedeId });
  control.addEventListener("change", () => alCambiar(Number(control.value)));
  return campo("sede", "Sede", control);
}

/** Catálogo auxiliar (presentaciones, medicamentos y fabricantes) para etiquetas y selectores. */
export async function catalogoBasico() {
  const [presentaciones, medicamentos, fabricantes] = await Promise.all([
    api.get("/presentaciones"), api.get("/medicamentos"), api.get("/fabricantes"),
  ]);
  const nombreMedicamento = new Map(medicamentos.map((m) => [m.id, m.nombre]));
  return {
    presentaciones,
    medicamentos,
    fabricantes,
    etiquetaPresentacion: (p) => `${nombreMedicamento.get(p.medicamento_id) ?? "?"} · ${p.descripcion} ${p.concentracion}`,
  };
}
