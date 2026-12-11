// StockAlert Cloud, F5-1: panel inicial con la identidad del actor (GET /yo).
// Solo muestra datos reales; las funciones de inventario, reservas, alertas y
// administración se incorporan en F5-3 a F5-6.
import { el, reemplazar } from "../dom.js";
import { ROLES, usuarioActual } from "../estado.js";

function textoRol(rol) {
  return rol === ROLES.ADMINISTRADOR ? "Administrador global" : "Operador";
}

function textoSede(usuario) {
  if (usuario.rol === ROLES.ADMINISTRADOR) return "Todas las sedes";
  return usuario.sede_id === null ? "Sin sede asignada" : `Sede n.º ${usuario.sede_id}`;
}

export function vistaInicio(contenedor) {
  const usuario = usuarioActual();
  reemplazar(contenedor,
    el("h1", {}, "Inicio"),
    el("section", { clase: "tarjeta", atributos: { "aria-labelledby": "titulo-sesion" } },
      el("h2", { atributos: { id: "titulo-sesion" } }, "Sesión activa"),
      el("dl", { clase: "datos" },
        el("dt", {}, "Rol"), el("dd", {}, textoRol(usuario.rol)),
        el("dt", {}, "Alcance"), el("dd", {}, textoSede(usuario)),
        el("dt", {}, "Identificador"), el("dd", {}, usuario.uid),
      ),
    ),
  );
}
