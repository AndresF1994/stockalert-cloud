// StockAlert Cloud, F5-1: arranque de la aplicación.
// 1. GET /yo identifica al actor (sesión de servidor por cookie).
// 2. Sin sesión (401) se muestra la vista "Sesión requerida".
// 3. El menú solo oculta opciones: el backend autoriza cada operación.
import { api, ErrorApi, EVENTO_SESION_INVALIDA } from "./api.js";
import { el, reemplazar } from "./dom.js";
import { crearEnrutador } from "./enrutador.js";
import { fijarUsuario, ROLES, usuarioActual } from "./estado.js";
import { vistaInicio } from "./vistas/inicio.js";
import { vistaError, vistaNoEncontrada } from "./vistas/mensajes.js";
import { vistaSinSesion } from "./vistas/sin-sesion.js";

const RUTA_SIN_SESION = "/sesion";
const SECCIONES = [{ ruta: "/inicio", texto: "Inicio" }];

const contenedor = document.getElementById("contenido");
const navegacion = document.getElementById("navegacion");
const zonaUsuario = document.getElementById("usuario");

function pintarNavegacion(rutaActiva) {
  const usuario = usuarioActual();
  navegacion.hidden = usuario === null;
  reemplazar(navegacion, usuario === null ? [] : SECCIONES.map(({ ruta, texto }) =>
    el("a", { atributos: { href: `#${ruta}`, "aria-current": ruta === rutaActiva ? "page" : null } }, texto)));
  reemplazar(zonaUsuario, usuario === null ? [] : [
    usuario.rol === ROLES.ADMINISTRADOR ? "Administrador global" : `Operador · sede ${usuario.sede_id}`,
  ]);
}

const enrutador = crearEnrutador({
  contenedor,
  rutas: { "/inicio": vistaInicio, [RUTA_SIN_SESION]: vistaSinSesion },
  porDefecto: "/inicio",
  noEncontrada: vistaNoEncontrada,
  resolver: (ruta) => {
    if (usuarioActual() === null) return RUTA_SIN_SESION;
    return ruta === RUTA_SIN_SESION ? "/inicio" : ruta;
  },
});

document.addEventListener("stockalert:vista", (evento) => pintarNavegacion(evento.detail.ruta));

async function iniciar() {
  try {
    fijarUsuario(await api.get("/yo"));
  } catch (error) {
    if (!(error instanceof ErrorApi && error.estado === 401)) {
      vistaError(contenedor, error);
      return;
    }
    fijarUsuario(null);
  }
  await enrutador.iniciar();
  // Una sesión caducada o revocada durante el uso devuelve a "Sesión requerida".
  document.addEventListener(EVENTO_SESION_INVALIDA, () => {
    fijarUsuario(null);
    enrutador.mostrar();
  });
}

iniciar();
