// StockAlert Cloud, F5-2: sedes según el rol (GET /sedes y GET /sedes/{id}).
// El administrador ve todas; el operador solo la suya. El backend autoriza.
import { api } from "../api.js";
import { el, reemplazar } from "../dom.js";
import { usuarioActual } from "../estado.js";

function tarjetaSede(sede) {
  return el("li", { clase: "tarjeta" },
    el("h2", {}, sede.nombre),
    el("dl", { clase: "datos" },
      el("dt", {}, "Código"), el("dd", {}, sede.codigo),
      el("dt", {}, "Estado"), el("dd", {}, sede.activa ? "Activa" : "Inactiva")));
}

async function pintar(contenedor, titulo, cargar) {
  const encabezado = el("h1", {}, titulo);
  reemplazar(contenedor, encabezado, el("p", { clase: "cargando" }, "Cargando…"));
  try {
    const sedes = await cargar();
    reemplazar(contenedor, encabezado, el("ul", { clase: "lista-tarjetas" }, sedes.map(tarjetaSede)));
  } catch (error) {
    if (error.estado === 401) return;
    reemplazar(contenedor, encabezado, el("p", { clase: "aviso aviso--error", atributos: { role: "alert" } },
      error.message));
  }
}

export function vistaSedes(contenedor) {
  return pintar(contenedor, "Sedes de la cadena", () => api.get("/sedes"));
}

export function vistaMiSede(contenedor) {
  const { sede_id: sedeId } = usuarioActual();
  return pintar(contenedor, "Mi sede", async () => [await api.get(`/sedes/${Number(sedeId)}`)]);
}
