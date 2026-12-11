// StockAlert Cloud, F5-6: administración de empleados, solo el administrador
// global. Usa el intermediario público `/administracion/empleados` (C9): sesión,
// CSRF y administrador se validan en el servicio público y otra vez en el privado.
import { api } from "../api.js";
import { aviso, boton, campo, entrada, formulario, mostrarError, selector, tabla, valor } from "../componentes.js";
import { el, fijarAtributo, reemplazar } from "../dom.js";
import { ROLES, esAdministrador, usuarioActual } from "../estado.js";
import { registrar } from "../escritura.js";
import {
  accionesPara, construirAsignacion, construirEmpleado, construirRecuperacion, METODOS_VERIFICACION, traducirError,
} from "../empleados-datos.js";

const ROLES_OPCIONES = [{ valor: ROLES.OPERADOR, texto: "Operador" }, { valor: ROLES.ADMINISTRADOR, texto: "Administrador global" }];

async function traducido(fn) {
  try { return await fn(); } catch (error) { throw traducirError(error); }
}

export async function vistaEmpleados(contenedor) {
  const titulo = el("h1", {}, "Empleados");
  if (!esAdministrador()) {
    reemplazar(contenedor, titulo, aviso("Solo el administrador global administra empleados.", "error"));
    return;
  }
  reemplazar(contenedor, titulo, el("p", { clase: "cargando" }, "Cargando…"));
  let sedes;
  try {
    sedes = await api.get("/sedes");
  } catch (error) {
    if (error.estado !== 401) reemplazar(contenedor, titulo, aviso(error.message, "error"));
    return;
  }
  const nombreSede = (id) => (id ? sedes.find((s) => s.id === id)?.nombre ?? `Sede ${id}` : "—");
  const opcionesSede = sedes.filter((s) => s.activa).map((s) => ({ valor: s.id, texto: s.nombre }));
  const listado = el("div", { atributos: { "aria-live": "polite" } });
  const panel = el("div");

  async function recargar() {
    const empleados = await traducido(() => api.get("/administracion/empleados"));
    reemplazar(listado, tabla({
      titulo: "Empleados registrados",
      columnas: [
        { titulo: "Nombre", valor: (e) => e.nombre_visible },
        { titulo: "Rol", valor: (e) => e.rol ?? "Sin rol" },
        { titulo: "Sede", valor: (e) => nombreSede(e.sede_id) },
        { titulo: "Estado", valor: (e) => (e.activo ? "Activo" : "Inactivo") },
        { titulo: "Acciones", valor: (e) => (accionesPara(usuarioActual(), e).propia
          ? "Tu cuenta" : boton("Gestionar", () => gestionar(e), { secundario: true })) },
      ],
      filas: empleados,
      vacio: "No hay empleados.",
    }));
  }
  async function cargar() {
    reemplazar(listado, el("p", { clase: "cargando" }, "Cargando…"));
    try { await recargar(); } catch (error) { if (error.estado !== 401) mostrarError(listado, error); }
  }

  function camposAsignacion(prefijo, { rol = ROLES.OPERADOR, sede = null } = {}) {
    const selRol = selector(ROLES_OPCIONES, { valor: rol, requerido: true });
    const selSede = selector(opcionesSede, { vacio: "Sin sede (administrador)", valor: sede });
    const sincronizar = () => { selSede.disabled = selRol.value === ROLES.ADMINISTRADOR; if (selSede.disabled) selSede.value = ""; };
    selRol.addEventListener("change", sincronizar);
    sincronizar();
    return { selRol, selSede, nodos: [campo(`${prefijo}-rol`, "Rol", selRol),
      campo(`${prefijo}-sede`, "Sede", selSede, "Obligatoria para un operador (exactamente una).")] };
  }

  function gestionar(e) {
    const acciones = accionesPara(usuarioActual(), e);
    const formularios = [];
    if (acciones.cambiarRol) {
      const a = camposAsignacion(`asig-${e.id}`, { rol: e.rol ?? ROLES.OPERADOR, sede: e.sede_id });
      formularios.push(formulario({
        titulo: "Cambiar rol o sede",
        campos: a.nodos,
        textoBoton: "Guardar asignación",
        confirmar: () => `¿Cambiar la asignación de ${e.nombre_visible}? Se cerrarán todas sus sesiones.`,
        alEnviar: async () => {
          const cuerpo = construirAsignacion({ rol: a.selRol.value, sede_id: a.selSede.value });
          return registrar(() => traducido(() => api.put(`/administracion/empleados/${Number(e.id)}/rol`, cuerpo)), recargar,
            (r) => `Asignación guardada: ${r.nombre_visible}, ${r.rol}${r.sede_id ? ` en ${nombreSede(r.sede_id)}` : ""}.`);
        },
      }));
    }
    const estado = (accion, textoBoton, pregunta, exito) => formulario({
      titulo: textoBoton,
      campos: [],
      textoBoton,
      confirmar: () => pregunta,
      alEnviar: async () => registrar(() => traducido(() => api.post(`/administracion/empleados/${Number(e.id)}/${accion}`, {})),
        async () => { await recargar(); reemplazar(panel); }, () => exito),
    });
    if (acciones.desactivar) {
      formularios.push(e.activo
        ? estado("desactivacion", "Desactivar", `¿Desactivar a ${e.nombre_visible}? Perderá el acceso y `
          + "se cerrarán sus sesiones.", `${e.nombre_visible} quedó desactivado.`)
        : estado("desactivacion", "Repetir desactivación", `¿Repetir la desactivación de ${e.nombre_visible}? `
          + "Úsalo si quedó pendiente de sincronizar con Identity Platform.", "Desactivación sincronizada."));
    }
    if (acciones.activar) {
      formularios.push(estado("activacion", "Activar", `¿Activar de nuevo a ${e.nombre_visible}?`,
        `${e.nombre_visible} quedó activo.`));
    }
    if (acciones.recuperarTotp) {
      formularios.push(formulario({
        titulo: "Recuperación de TOTP",
        campos: [
          aviso("Solo tras verificar la identidad fuera de banda. Se cierran sus sesiones, se invalida la contraseña "
            + "y se eliminan sus segundos factores: deberá restablecer la contraseña e inscribir un nuevo TOTP. "
            + "No hay bypass de MFA."),
          campo(`rec-metodo-${e.id}`, "Método de verificación", selector(METODOS_VERIFICACION, { vacio: "Elige un método", requerido: true })),
          campo(`rec-ref-${e.id}`, "Referencia interna", entrada({ name: "referencia", maxlength: 120, required: true,
            autocomplete: "off" }), "Por ejemplo, el número de acta. Sin datos personales."),
        ],
        textoBoton: "Iniciar recuperación",
        confirmar: () => `¿Confirmas que verificaste la identidad de ${e.nombre_visible} y quieres recuperar su TOTP?`,
        alEnviar: async (form) => {
          const cuerpo = construirRecuperacion({ metodo: valor(form, `rec-metodo-${e.id}`), referencia: valor(form, "referencia") });
          return registrar(async () => {
            const r = await traducido(() => api.post(`/administracion/empleados/${Number(e.id)}/recuperacion-totp`, cuerpo));
            form.reset();
            return r;
          }, recargar, (r) => `Recuperación aplicada a ${r.nombre_visible}.`);
        },
      }));
    }
    reemplazar(panel, el("section", { clase: "tarjeta" }, el("h2", {}, `Gestionar: ${e.nombre_visible}`),
      formularios.length ? null : aviso("No hay acciones disponibles para este empleado."), ...formularios,
      boton("Cerrar", () => reemplazar(panel), { secundario: true })));
    const encabezado = panel.querySelector("h2");
    if (encabezado) { fijarAtributo(encabezado, "tabindex", "-1"); encabezado.focus(); }
  }

  const nueva = camposAsignacion("nuevo");
  const crear = formulario({
    titulo: "Nuevo empleado",
    campos: [
      campo("nuevo-email", "Correo", entrada({ name: "email", type: "email", maxlength: 254, required: true, autocomplete: "off" }),
        "Se usa solo para crear la cuenta en Identity Platform; no se guarda en la base de datos."),
      campo("nuevo-nombre", "Nombre visible", entrada({ name: "nombre_visible", maxlength: 120, required: true })),
      ...nueva.nodos,
    ],
    textoBoton: "Crear empleado",
    confirmar: (form) => `¿Crear la cuenta de ${valor(form, "nombre_visible").trim()}?`,
    alEnviar: async (form) => {
      const cuerpo = construirEmpleado({ email: valor(form, "email"), nombre_visible: valor(form, "nombre_visible"),
        rol: nueva.selRol.value, sede_id: nueva.selSede.value });
      return registrar(async () => {
        const r = await traducido(() => api.post("/administracion/empleados", cuerpo));
        form.reset();
        nueva.selRol.dispatchEvent(new Event("change"));
        return r;
      }, recargar, (r) => `Empleado creado: ${r.nombre_visible} (#${r.id}). Deberá inscribir su TOTP al iniciar sesión.`);
    },
  });

  reemplazar(contenedor, titulo,
    aviso("Las cuentas se gestionan a través del servicio privado de administración; el navegador no accede a "
      + "Identity Platform ni a credenciales."),
    listado, panel, crear);
  await cargar();
}
