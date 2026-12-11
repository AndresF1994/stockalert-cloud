// StockAlert Cloud, F5-3: inventario administrativo por sede y lote
// (GET /sedes/{id}/inventario). Administrador: cualquier sede; operador: la suya
// (C1, el backend lo exige). Bloqueo y desbloqueo solo para el administrador
// (PN-02.P1 provisional); bloquear cancela las reservas activas del lote (PN-01.A).
import { api } from "../api.js";
import {
  aviso, boton, campo, catalogoBasico, entrada, formulario, mostrarError, selector, selectorSede, sedesPermitidas,
  tabla, valor,
} from "../componentes.js";
import { el, fecha, reemplazar } from "../dom.js";
import { esAdministrador, usuarioActual } from "../estado.js";
import { registrar } from "../escritura.js";
import { construirBloqueo } from "../movimientos-datos.js";

const ESTADOS = [
  { valor: "VIGENTE", texto: "Vigente" }, { valor: "VENCIDO", texto: "Vencido" }, { valor: "BLOQUEADO", texto: "Bloqueado" },
];

export async function vistaInventario(contenedor) {
  const titulo = el("h1", {}, "Inventario por sede");
  reemplazar(contenedor, titulo, el("p", { clase: "cargando" }, "Cargando…"));
  let sedes;
  let catalogo;
  try {
    [sedes, catalogo] = await Promise.all([sedesPermitidas(), catalogoBasico()]);
  } catch (error) {
    if (error.estado !== 401) reemplazar(contenedor, titulo, aviso(error.message, "error"));
    return;
  }
  let sedeId = esAdministrador() ? sedes[0]?.id : usuarioActual().sede_id;
  let existencias = [];
  const resultados = el("div", { atributos: { "aria-live": "polite" } });
  const panelBloqueo = el("div");

  const filtroPres = selector(catalogo.presentaciones.map((p) => ({ valor: p.id, texto: catalogo.etiquetaPresentacion(p) })),
    { vacio: "Todas las presentaciones" });
  const filtroEstado = selector(ESTADOS, { vacio: "Todos los estados" });
  const filtroTexto = entrada({ type: "search", maxlength: 100, autocomplete: "off" });
  const agotados = el("input", { atributos: { type: "checkbox", checked: true } });

  function pintar() {
    const texto = filtroTexto.value.trim().toLowerCase();
    const filas = existencias.filter((e) => (!filtroEstado.value || e.estado === filtroEstado.value)
      && (!texto || `${e.medicamento} ${e.presentacion} ${e.numero_lote}`.toLowerCase().includes(texto)));
    const columnas = [
      { titulo: "Medicamento", valor: (e) => e.medicamento },
      { titulo: "Presentación", valor: (e) => e.presentacion },
      { titulo: "Lote", valor: (e) => e.numero_lote },
      { titulo: "Vencimiento", valor: (e) => fecha(e.fecha_vencimiento) },
      { titulo: "Estado", valor: (e) => el("span", { clase: `estado estado--${e.estado.toLowerCase()}` }, e.estado) },
      { titulo: "Física", valor: (e) => String(e.cantidad_fisica) },
      { titulo: "Reservada", valor: (e) => String(e.cantidad_reservada) },
      { titulo: "Disponible", valor: (e) => String(e.cantidad_disponible) },
      { titulo: "Para venta", valor: (e) => String(e.disponible_para_venta) },
      { titulo: "Notas", valor: (e) => [e.control_especial ? "Control especial" : null,
        e.presentacion_activa ? null : "Presentación inactiva"].filter(Boolean).join(" · ") || "—" },
    ];
    if (esAdministrador()) {
      columnas.push({ titulo: "Acción", valor: (e) => boton(e.estado === "BLOQUEADO" ? "Desbloquear" : "Bloquear",
        async () => abrirBloqueo(e), { secundario: true }) });
    }
    reemplazar(resultados, tabla({ titulo: `Existencias (${filas.length})`, columnas, filas,
      vacio: "No hay existencias con estos filtros." }));
  }

  async function recargar() {
    const parametros = new URLSearchParams({ incluir_agotados: String(agotados.checked) });
    if (filtroPres.value) parametros.set("presentacion_id", String(Number(filtroPres.value)));
    existencias = await api.get(`/sedes/${Number(sedeId)}/inventario?${parametros}`);
    pintar();
  }

  async function cargar() {
    reemplazar(resultados, el("p", { clase: "cargando" }, "Cargando…"));
    try {
      await recargar();
    } catch (error) {
      if (error.estado !== 401) mostrarError(resultados, error);
    }
  }

  function abrirBloqueo(e) {
    const desbloquear = e.estado === "BLOQUEADO";
    const accion = desbloquear ? "desbloqueo" : "bloqueo";
    reemplazar(panelBloqueo, formulario({
      titulo: `${desbloquear ? "Desbloquear" : "Bloquear"} lote ${e.numero_lote} (${e.presentacion})`,
      campos: [campo("motivo-bloqueo", "Motivo", entrada({ required: true, maxlength: 200 }))],
      textoBoton: desbloquear ? "Desbloquear lote" : "Bloquear lote",
      confirmar: () => (desbloquear ? `¿Desbloquear el lote ${e.numero_lote} en esta sede?`
        : `¿Bloquear el lote ${e.numero_lote}? Se cancelarán las reservas activas sobre él en esta sede (PN-01.A).`),
      alEnviar: async (form) => {
        const cuerpo = construirBloqueo(valor(form, "motivo-bloqueo"));
        return registrar(() => api.post(`/sedes/${Number(sedeId)}/lotes/${Number(e.lote_id)}/${accion}`, cuerpo),
          recargar, (r) => {
            const canceladas = r.reservas_canceladas.length ? ` Reservas canceladas: ${r.reservas_canceladas.join(", ")}.` : "";
            return r.cambio_aplicado ? `Lote ${r.bloqueada ? "bloqueado" : "desbloqueado"}.${canceladas}`
              : "El lote ya estaba en ese estado; no hubo cambios.";
          });
      },
      extra: [boton("Cerrar", () => reemplazar(panelBloqueo), { secundario: true })],
    }));
    panelBloqueo.querySelector("input")?.focus();
  }

  for (const control of [filtroPres, agotados]) control.addEventListener("change", cargar);
  filtroEstado.addEventListener("change", pintar);
  filtroTexto.addEventListener("input", pintar);

  reemplazar(contenedor, titulo,
    el("div", { clase: "filtros" },
      selectorSede(sedes, sedeId, (id) => { sedeId = id; reemplazar(panelBloqueo); cargar(); }),
      campo("filtro-presentacion", "Presentación", filtroPres),
      campo("filtro-estado", "Estado", filtroEstado),
      campo("filtro-texto", "Buscar (medicamento o lote)", filtroTexto),
      el("div", { clase: "campo campo--casilla" }, agotados, el("label", { atributos: { for: "incluir-agotados" } },
        "Incluir agotados"))),
    panelBloqueo, resultados);
  agotados.id = "incluir-agotados";
  await cargar();
}
