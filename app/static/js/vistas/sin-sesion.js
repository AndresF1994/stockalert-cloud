// StockAlert Cloud, F5-1: no hay sesión válida. El inicio de sesión con
// Identity Platform y TOTP llega en F5-2; aquí no se simula ningún acceso.
import { el, reemplazar } from "../dom.js";

export function vistaSinSesion(contenedor) {
  reemplazar(contenedor,
    el("h1", {}, "Sesión requerida"),
    el("p", { clase: "aviso", atributos: { role: "status" } },
      "No hay una sesión activa o ha caducado por inactividad."),
    el("p", {}, "El inicio de sesión desde esta interfaz todavía no está disponible."),
  );
}
