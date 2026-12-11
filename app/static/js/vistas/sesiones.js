// StockAlert Cloud, F5-2: sesiones del propio usuario (GET y DELETE /sesiones).
import { api } from "../api.js";
import { conBotonOcupado, el, fechaHora, reemplazar } from "../dom.js";

export function crearVistaSesiones({ alCerrarTodas }) {
  return async function vistaSesiones(contenedor) {
    const titulo = el("h1", {}, "Mis sesiones");
    const zonaMensaje = el("div", { atributos: { "aria-live": "polite" } });
    reemplazar(contenedor, titulo, el("p", { clase: "cargando" }, "Cargando…"));
    let sesiones;
    try {
      sesiones = await api.get("/sesiones");
    } catch (error) {
      if (error.estado === 401) return; // main.js vuelve al inicio de sesión
      reemplazar(contenedor, titulo, el("p", { clase: "aviso aviso--error", atributos: { role: "alert" } },
        error.message));
      return;
    }

    const filas = sesiones.map((s) => {
      let accion = el("span", { clase: "etiqueta" }, "Esta sesión");
      if (!s.actual) {
        accion = el("button", { clase: "boton boton--secundario", atributos: { type: "button" } }, "Cerrar");
        accion.addEventListener("click", async () => {
          try {
            await conBotonOcupado(accion, () => api.delete(`/sesiones/${Number(s.id)}`));
            vistaSesiones(contenedor);
          } catch (error) {
            if (error.estado !== 401) reemplazar(zonaMensaje, el("p", { clase: "aviso aviso--error",
              atributos: { role: "alert" } }, error.message));
          }
        });
      }
      return el("tr", {},
        el("td", { atributos: { "data-titulo": "Dispositivo" } }, s.dispositivo || "Desconocido"),
        el("td", { atributos: { "data-titulo": "Inicio" } }, fechaHora(s.creada_en)),
        el("td", { atributos: { "data-titulo": "Última actividad" } }, fechaHora(s.ultima_actividad_en)),
        el("td", { atributos: { "data-titulo": "Caduca" } }, fechaHora(s.expira_en)),
        el("td", {}, accion));
    });

    const todas = el("button", { clase: "boton boton--secundario", atributos: { type: "button" } },
      "Cerrar todas las sesiones");
    todas.addEventListener("click", async () => {
      try {
        await conBotonOcupado(todas, () => api.delete("/sesiones"));
        await alCerrarTodas();
      } catch (error) {
        if (error.estado !== 401) reemplazar(zonaMensaje, el("p", { clase: "aviso aviso--error",
          atributos: { role: "alert" } }, error.message));
      }
    });

    reemplazar(contenedor, titulo, zonaMensaje,
      el("div", { clase: "tabla-adaptable" }, el("table", {},
        el("caption", {}, "Sesiones abiertas de tu cuenta"),
        el("thead", {}, el("tr", {},
          ...["Dispositivo", "Inicio", "Última actividad", "Caduca", "Acción"].map((t) =>
            el("th", { atributos: { scope: "col" } }, t)))),
        el("tbody", {}, filas))),
      el("div", { clase: "acciones" }, todas));
  };
}
