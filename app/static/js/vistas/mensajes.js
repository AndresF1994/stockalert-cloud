// StockAlert Cloud, F5-1: vistas de error y de ruta inexistente.
import { el, reemplazar } from "../dom.js";

export function vistaNoEncontrada(contenedor) {
  reemplazar(contenedor,
    el("h1", {}, "Página no encontrada"),
    el("p", {}, "La sección solicitada no existe."),
    el("p", {}, el("a", { atributos: { href: "#/inicio" } }, "Volver al inicio")),
  );
}

export function vistaError(contenedor, error) {
  const mensaje = error && typeof error.message === "string" && error.message
    ? error.message : "Se produjo un error inesperado.";
  reemplazar(contenedor,
    el("h1", {}, "No se pudo cargar la aplicación"),
    el("p", { clase: "aviso aviso--error", atributos: { role: "alert" } }, mensaje),
    error && error.codigo ? el("p", {}, `Código: ${error.codigo}`) : null,
  );
}

export function vistaSinPermiso(contenedor) {
  reemplazar(contenedor,
    el("h1", {}, "Sin permiso"),
    el("p", { clase: "aviso aviso--error", atributos: { role: "alert" } },
      "Esta sección no está disponible para tu rol."),
    el("p", {}, el("a", { atributos: { href: "#/inicio" } }, "Volver al inicio")),
  );
}
