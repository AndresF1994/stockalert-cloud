// StockAlert Cloud, F5-2: arranque de la aplicación.
// 1. GET /yo identifica al actor (sesión de servidor por cookie).
// 2. Sin sesión se muestra el inicio de sesión (Identity Platform + TOTP).
// 3. La navegación depende del rol; el backend autoriza cada operación.
import { api, ErrorApi, EVENTO_SESION_INVALIDA } from "./api.js";
import { conBotonOcupado, el, reemplazar } from "./dom.js";
import { crearEnrutador } from "./enrutador.js";
import { fijarUsuario, ROLES, usuarioActual } from "./estado.js";
import { RUTA_ACCESO, RUTA_INICIO, RUTA_SIN_PERMISO, resolverRuta, seccionesPara } from "./navegacion.js";
import { vistaCatalogo } from "./vistas/catalogo.js";
import { vistaInicio } from "./vistas/inicio.js";
import { crearVistaInicioSesion } from "./vistas/inicio-sesion.js";
import { vistaError, vistaNoEncontrada, vistaSinPermiso } from "./vistas/mensajes.js";
import { vistaInventario } from "./vistas/inventario.js";
import { vistaMovimientos } from "./vistas/movimientos.js";
import { vistaReservas } from "./vistas/reservas.js";
import { vistaAlertas } from "./vistas/alertas.js";
import { vistaPrecios } from "./vistas/precios.js";
import { vistaEmpleados } from "./vistas/empleados.js";
import { vistaMiSede, vistaSedes } from "./vistas/sedes.js";
import { crearVistaSesiones } from "./vistas/sesiones.js";

const contenedor = document.getElementById("contenido");
const navegacion = document.getElementById("navegacion");
const zonaUsuario = document.getElementById("usuario");
let avisoAcceso = null;

async function cargarUsuario() {
  try {
    fijarUsuario(await api.get("/yo"));
  } catch (error) {
    if (!(error instanceof ErrorApi && error.estado === 401)) throw error;
    fijarUsuario(null);
  }
}

function salir(mensaje) {
  fijarUsuario(null);
  avisoAcceso = mensaje;
  enrutador.ir(RUTA_ACCESO);
}

async function cerrarSesion(boton) {
  try {
    await conBotonOcupado(boton, () => api.delete("/sesiones/actual"));
  } catch (error) {
    if (!(error instanceof ErrorApi && error.estado === 401)) {
      reemplazar(zonaUsuario, el("span", { clase: "aviso aviso--error", atributos: { role: "alert" } },
        "No se pudo cerrar la sesión. Inténtalo de nuevo."));
      return;
    }
  }
  salir("Has cerrado la sesión.");
}

function pintarCabecera(rutaActiva) {
  const usuario = usuarioActual();
  navegacion.hidden = usuario === null;
  reemplazar(navegacion, seccionesPara(usuario).map(({ ruta, texto }) =>
    el("a", { atributos: { href: `#${ruta}`, "aria-current": ruta === rutaActiva ? "page" : null } }, texto)));
  if (usuario === null) {
    reemplazar(zonaUsuario);
    return;
  }
  const boton = el("button", { clase: "boton boton--secundario", atributos: { type: "button" } }, "Cerrar sesión");
  boton.addEventListener("click", () => cerrarSesion(boton));
  reemplazar(zonaUsuario,
    el("span", {}, usuario.rol === ROLES.ADMINISTRADOR ? "Administrador global" : `Operador · sede ${usuario.sede_id}`),
    boton);
}

const enrutador = crearEnrutador({
  contenedor,
  rutas: {
    [RUTA_INICIO]: vistaInicio,
    [RUTA_ACCESO]: crearVistaInicioSesion({
      alCompletar: async () => {
        await cargarUsuario();
        enrutador.ir(RUTA_INICIO);
      },
      mensajeInicial: () => {
        const mensaje = avisoAcceso;
        avisoAcceso = null;
        return mensaje;
      },
    }),
    [RUTA_SIN_PERMISO]: vistaSinPermiso,
    "/sedes": vistaSedes,
    "/mi-sede": vistaMiSede,
    "/catalogo": vistaCatalogo,
    "/inventario": vistaInventario,
    "/movimientos": vistaMovimientos,
    "/reservas": vistaReservas,
    "/alertas": vistaAlertas,
    "/precios": vistaPrecios,
    "/empleados": vistaEmpleados,
    "/sesiones": crearVistaSesiones({ alCerrarTodas: async () => salir("Se cerraron todas tus sesiones.") }),
  },
  porDefecto: RUTA_INICIO,
  noEncontrada: vistaNoEncontrada,
  resolver: (ruta) => resolverRuta(usuarioActual(), ruta),
});

document.addEventListener("stockalert:vista", (evento) => pintarCabecera(evento.detail.ruta));

async function iniciar() {
  try {
    await cargarUsuario();
  } catch (error) {
    vistaError(contenedor, error);
    return;
  }
  await enrutador.iniciar();
  // Una sesión caducada o revocada durante el uso devuelve al inicio de sesión.
  document.addEventListener(EVENTO_SESION_INVALIDA, () => {
    if (usuarioActual() !== null) salir("Tu sesión caducó o fue cerrada. Inicia sesión de nuevo.");
  });
}

iniciar();
