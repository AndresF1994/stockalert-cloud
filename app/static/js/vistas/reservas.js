// StockAlert Cloud, F5-4: disponibilidad entre sedes (GET /disponibilidad, C1)
// y reservas (PN-01, D1–D5). El frontend solo OFRECE acciones; el backend
// aplica sedes, estados, FEFO, la vigencia de 24 horas y la expiración.
import { api } from "../api.js";
import {
  aviso, boton, campo, catalogoBasico, entrada, formulario, mostrarError, mostrarResultado, selector, tabla, valor,
} from "../componentes.js";
import { el, fechaHora, fijarAtributo, reemplazar } from "../dom.js";
import { esAdministrador, usuarioActual } from "../estado.js";
import { registrar } from "../escritura.js";
import { crearOperacionIdempotente } from "../idempotencia.js";
import {
  construirReserva, ESTADOS_RESERVA, puedeCancelar, puedeCrear, puedeEntregar, rutaBusqueda,
} from "../reservas-datos.js";

function enviarIdempotente(operacion, ruta, cuerpo) {
  return operacion.ejecutar(ruta, cuerpo, (clave) => api.post(ruta, cuerpo, { cabeceras: { "Idempotency-Key": clave } }));
}

export async function vistaReservas(contenedor) {
  const titulo = el("h1", {}, "Disponibilidad y reservas");
  reemplazar(contenedor, titulo, el("p", { clase: "cargando" }, "Cargando…"));
  let catalogo;
  let sedes;
  try {
    [catalogo, sedes] = await Promise.all([catalogoBasico(),
      esAdministrador() ? api.get("/sedes") : Promise.resolve(null)]);
  } catch (error) {
    if (error.estado !== 401) reemplazar(contenedor, titulo, aviso(error.message, "error"));
    return;
  }
  const usuario = usuarioActual();
  const etiquetas = new Map(catalogo.presentaciones.map((p) => [p.id, catalogo.etiquetaPresentacion(p)]));
  const nombresSede = new Map((sedes ?? []).map((s) => [s.id, s.nombre]));
  const nombreSede = (id) => nombresSede.get(id) ?? `Sede ${id}`;
  // Una operación idempotente por (acción, reserva): el reintento reutiliza la clave.
  const operaciones = new Map();
  const operacionPara = (clave) => {
    if (!operaciones.has(clave)) operaciones.set(clave, crearOperacionIdempotente());
    return operaciones.get(clave);
  };
  const operacionCrear = crearOperacionIdempotente();

  // ---------------------------------------------------------------- disponibilidad
  const vendibles = catalogo.presentaciones.filter((p) => p.activa && !p.control_especial);
  const presDisp = selector(vendibles.map((p) => ({ valor: p.id, texto: etiquetas.get(p.id) })),
    { vacio: "Elige una presentación", requerido: true });
  const zonaDisp = el("div", { atributos: { "aria-live": "polite" } });
  const consultarDisp = formulario({
    titulo: "Disponibilidad por sede",
    campos: [campo("disp-presentacion", "Presentación", presDisp)],
    textoBoton: "Consultar",
    alEnviar: async () => {
      if (!presDisp.value) throw new Error("Elige una presentación.");
      const d = await api.get(`/disponibilidad?presentacion_id=${Number(presDisp.value)}`);
      d.sedes.forEach((s) => nombresSede.set(s.sede_id, s.sede));
      reemplazar(zonaDisp, d.nota ? aviso(d.nota) : null, tabla({
        titulo: `${d.medicamento} · ${d.presentacion}${d.operable ? "" : " (no operable)"}`,
        columnas: [
          { titulo: "Sede", valor: (s) => s.sede },
          { titulo: "Física", valor: (s) => s.cantidad_fisica },
          { titulo: "Reservada", valor: (s) => s.cantidad_reservada },
          { titulo: "Para venta", valor: (s) => s.disponible_para_venta },
          { titulo: "Vencidas", valor: (s) => s.unidades_vencidas },
          { titulo: "Bloqueadas", valor: (s) => s.unidades_bloqueadas },
        ],
        filas: d.sedes,
      }));
      if (puedeCrear(usuario)) {
        const opciones = d.sedes.filter((s) => s.sede_id !== usuario.sede_id && s.disponible_para_venta > 0);
        reemplazar(selRecogida, el("option", { atributos: { value: "" } }, "Elige la sede de recogida"),
          ...opciones.map((s) => el("option", { atributos: { value: String(s.sede_id) } },
            `${s.sede} (${s.disponible_para_venta} para venta)`)));
        presReserva.value = presDisp.value;
      }
      return null;
    },
  });

  // ---------------------------------------------------------------- crear (D2)
  const selRecogida = selector([], { vacio: "Consulta primero la disponibilidad", requerido: true });
  // PN-09.P1: la cadena de frío queda fuera de nuevas reservas.
  const presReserva = selector(vendibles.filter((p) => !p.cadena_frio).map((p) => ({ valor: p.id, texto: etiquetas.get(p.id) })),
    { vacio: "Elige una presentación", requerido: true });
  const crear = puedeCrear(usuario) ? formulario({
    titulo: "Nueva reserva",
    campos: [
      campo("res-presentacion", "Presentación", presReserva),
      campo("res-recogida", "Sede de recogida", selRecogida,
        "Las unidades se apartan por FEFO en esa sede durante 24 horas; el cliente recoge allí."),
      campo("res-cantidad", "Cantidad", entrada({ name: "cantidad", type: "number", min: 1, max: 1000000, step: 1, required: true })),
    ],
    textoBoton: "Reservar",
    confirmar: () => "¿Crear la reserva? Las unidades quedarán apartadas durante 24 horas.",
    alEnviar: async (form) => {
      const cuerpo = construirReserva(usuario, { sede_recogida_id: selRecogida.value,
        presentacion_id: presReserva.value, cantidad: valor(form, "cantidad") });
      return registrar(async () => {
        const r = await enviarIdempotente(operacionCrear, "/reservas", cuerpo);
        form.reset();
        return r;
      }, cargarListado, (r) => `Reserva ${r.codigo} (#${r.id}) creada: expira ${fechaHora(r.expira_en)}.`);
    },
  }) : aviso(esAdministrador()
    ? "El administrador consulta reservas, pero no las crea, entrega ni cancela (D2, D3)."
    : "Tu usuario no tiene sede asignada.");

  // ---------------------------------------------------------------- búsqueda (D5)
  const zonaDetalle = el("div", { atributos: { "aria-live": "polite" } });
  // Resultado de entrega o cancelación: fuera del detalle, para que la recarga
  // del detalle no borre la confirmación de una escritura ya registrada.
  const zonaAccion = el("div", { atributos: { "aria-live": "polite" } });
  const verDetalle = (r) => { reemplazar(zonaAccion); mostrarDetalle(r); };
  const buscar = formulario({
    titulo: "Buscar reserva",
    campos: [campo("res-busqueda", "Código o número", entrada({ name: "busqueda", maxlength: 20, autocomplete: "off",
      required: true }), "Ejemplo: R-1A2B3C4D5E o 42.")],
    textoBoton: "Buscar",
    alEnviar: async (form) => {
      verDetalle(await api.get(rutaBusqueda(valor(form, "busqueda"))));
      return null;
    },
  });

  function mostrarDetalle(r) {
    const datos = [
      ["Código", r.codigo], ["Estado", r.vencida && r.estado === "ACTIVA" ? "ACTIVA (vencida, pendiente de expirar)" : r.estado],
      ["Presentación", etiquetas.get(r.presentacion_id) ?? r.presentacion_id], ["Cantidad", r.cantidad],
      ["Sede solicitante", nombreSede(r.sede_solicitante_id)], ["Sede de recogida", nombreSede(r.sede_recogida_id)],
      ["Creada", fechaHora(r.creada_en)], ["Expira", fechaHora(r.expira_en)],
      ["Cerrada", r.cerrada_en ? `${fechaHora(r.cerrada_en)} (${r.motivo_cierre ?? "—"})` : "—"],
      ["Lotes asignados", r.asignaciones.map((a) => `lote #${a.lote_id}: ${a.cantidad}`).join("; ") || "—"],
    ];
    const acciones = [];
    const zonaBotones = el("div", { clase: "acciones" });
    // `boton()` no pasa el evento al callback y ya desactiva el botón mientras
    // dura la acción. Tras una escritura registrada, la reserva dejó de estar
    // ACTIVA: se retiran las acciones y una pulsación posterior no escribe.
    let registrada = false;
    const accion = (texto, sufijo, pregunta) => boton(texto, async () => {
      if (registrada || !window.confirm(pregunta)) return;
      try {
        const resultado = await registrar(
          async () => {
            const x = await enviarIdempotente(operacionPara(`${sufijo}-${r.id}`), `/reservas/${Number(r.id)}/${sufijo}`, {});
            registrada = true;
            reemplazar(zonaBotones);
            return x;
          },
          async () => { mostrarDetalle(await api.get(`/reservas/${Number(r.id)}`)); await cargarListado(); },
          (x) => sufijo === "entrega"
            ? `Reserva ${x.codigo} entregada (salida #${x.movimiento_salida_id}).` : `Reserva ${x.codigo} cancelada.`);
        mostrarResultado(zonaAccion, resultado);
      } catch (error) {
        if (error.estado !== 401) mostrarError(zonaAccion, error);
      }
    }, { secundario: sufijo !== "entrega" });
    if (!r.vencida && puedeEntregar(usuario, r)) {
      acciones.push(accion("Confirmar entrega", "entrega", `¿Confirmar la entrega de ${r.cantidad} unidades de la reserva ${r.codigo}?`));
    }
    if (!r.vencida && puedeCancelar(usuario, r)) {
      acciones.push(accion("Cancelar reserva", "cancelacion", `¿Cancelar la reserva ${r.codigo}? Se liberarán las unidades.`));
    }
    reemplazar(zonaDetalle, el("section", { clase: "tarjeta" }, el("h2", {}, `Reserva ${r.codigo}`),
      el("dl", { clase: "detalle" }, ...datos.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, String(v))])),
      r.vencida && r.estado === "ACTIVA" ? aviso("La reserva superó su vigencia de 24 horas: no admite entrega ni cancelación.") : null,
      zonaBotones));
    reemplazar(zonaBotones, ...acciones);
    // Accesibilidad: el foco pasa al detalle recién mostrado.
    const encabezado = zonaDetalle.querySelector("h2");
    if (encabezado) { fijarAtributo(encabezado, "tabindex", "-1"); encabezado.focus(); }
  }

  // ---------------------------------------------------------------- listado (D1)
  const filtroEstado = selector(ESTADOS_RESERVA.map((e) => ({ valor: e, texto: e })), { vacio: "Todos los estados" });
  const filtroSede = sedes ? selector(sedes.map((s) => ({ valor: s.id, texto: s.nombre })), { vacio: "Todas las sedes" }) : null;
  const listado = el("div", { atributos: { "aria-live": "polite" } });
  async function cargarListado() {
    const p = new URLSearchParams({ limite: "50" });
    if (filtroEstado.value) p.set("estado", filtroEstado.value);
    if (filtroSede && filtroSede.value) p.set("sede_id", String(Number(filtroSede.value)));
    const filas = await api.get(`/reservas?${p}`);
    reemplazar(listado, tabla({
      titulo: "Reservas recientes",
      columnas: [
        { titulo: "Código", valor: (r) => boton(r.codigo, () => verDetalle(r), { secundario: true }) },
        { titulo: "Estado", valor: (r) => (r.vencida && r.estado === "ACTIVA" ? "ACTIVA (vencida)" : r.estado) },
        { titulo: "Presentación", valor: (r) => etiquetas.get(r.presentacion_id) ?? r.presentacion_id },
        { titulo: "Cantidad", valor: (r) => r.cantidad },
        { titulo: "Solicitante", valor: (r) => nombreSede(r.sede_solicitante_id) },
        { titulo: "Recogida", valor: (r) => nombreSede(r.sede_recogida_id) },
        { titulo: "Expira", valor: (r) => fechaHora(r.expira_en) },
      ],
      filas,
      vacio: "No hay reservas con estos filtros.",
    }));
  }
  async function cargarSeguro() {
    reemplazar(listado, el("p", { clase: "cargando" }, "Cargando…"));
    try { await cargarListado(); } catch (error) { if (error.estado !== 401) mostrarError(listado, error); }
  }
  for (const f of [filtroEstado, filtroSede]) if (f) f.addEventListener("change", cargarSeguro);

  reemplazar(contenedor, titulo, consultarDisp, zonaDisp, crear, buscar, zonaDetalle, zonaAccion,
    el("h2", {}, "Listado"),
    el("div", { clase: "filtros" }, campo("res-filtro-estado", "Estado", filtroEstado),
      filtroSede ? campo("res-filtro-sede", "Sede", filtroSede) : null),
    listado);
  await cargarSeguro();
}
