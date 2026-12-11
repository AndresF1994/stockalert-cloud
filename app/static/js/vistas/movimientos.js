// StockAlert Cloud, F5-3: historial y registro de entradas, salidas y ajustes
// (POST /sedes/{id}/entradas|salidas|ajustes con Idempotency-Key).
// El backend aplica FEFO, reservas, vencimiento, control especial y permisos;
// aquí solo se validan formatos y se confirma antes de enviar.
import { api } from "../api.js";
import {
  aviso, boton, campo, catalogoBasico, entrada, formulario, mostrarError, selector, selectorSede, sedesPermitidas,
  tabla, valor,
} from "../componentes.js";
import { el, fecha, fechaHora, reemplazar } from "../dom.js";
import { esAdministrador, usuarioActual } from "../estado.js";
import { registrar } from "../escritura.js";
import { crearOperacionIdempotente } from "../idempotencia.js";
import { construirAjuste, construirEntrada, construirSalida, MOTIVOS_AJUSTE } from "../movimientos-datos.js";

const TIPOS = { ENTRADA: "Entrada", SALIDA: "Salida", AJUSTE_POSITIVO: "Ajuste +", AJUSTE_NEGATIVO: "Ajuste −" };

/** Envía un movimiento con su clave de idempotencia (reutilizada si se reintenta igual). */
function enviarMovimiento(operacion, ruta, cuerpo) {
  return operacion.ejecutar(ruta, cuerpo, (clave) => api.post(ruta, cuerpo, { cabeceras: { "Idempotency-Key": clave } }));
}

/** Lista de líneas editable: `crearFila()` devuelve { nodo, leer }. */
function lineasEditables(crearFila, textoAgregar) {
  const filas = [];
  const lista = el("div", { clase: "lineas" });
  const agregar = () => {
    const fila = crearFila();
    const quitar = boton("Quitar", () => {
      if (filas.length === 1) return;
      filas.splice(filas.indexOf(fila), 1);
      contenedorFila.remove();
    }, { secundario: true });
    const contenedorFila = el("fieldset", { clase: "linea" }, el("legend", {}, "Línea"), fila.nodo, quitar);
    filas.push(fila);
    lista.append(contenedorFila);
    return fila;
  };
  agregar();
  return {
    nodo: el("div", {}, lista, boton(textoAgregar, async () => { agregar(); }, { secundario: true })),
    leer: () => filas.map((f) => f.leer()),
    reiniciar: (datos = [null]) => {
      filas.length = 0;
      reemplazar(lista);
      for (const d of datos) {
        const f = agregar();
        if (d) f.fijar(d);
      }
    },
  };
}

let contador = 0;
const idUnico = (base) => `${base}-${(contador += 1)}`;

export async function vistaMovimientos(contenedor) {
  const titulo = el("h1", {}, "Movimientos de inventario");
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
  const historial = el("div", { atributos: { "aria-live": "polite" } });
  const zonaFormulario = el("div");
  const opcionesPres = catalogo.presentaciones.filter((p) => p.activa && !p.control_especial)
    .map((p) => ({ valor: p.id, texto: catalogo.etiquetaPresentacion(p) }));
  const opcionesFab = catalogo.fabricantes.filter((f) => f.activo).map((f) => ({ valor: f.id, texto: f.nombre }));
  const etiquetaExistencia = (e) => `${e.medicamento} ${e.presentacion} · lote ${e.numero_lote} · vence ${fecha(e.fecha_vencimiento)}`
    + ` · física ${e.cantidad_fisica}, disponible ${e.cantidad_disponible} (${e.estado})`;

  async function cargarHistorial() {
    const movimientos = await api.get(`/sedes/${Number(sedeId)}/movimientos?limite=50`);
    reemplazar(historial, tabla({ titulo: "Últimos 50 movimientos", filas: movimientos, vacio: "Sin movimientos.", columnas: [
      { titulo: "Fecha", valor: (m) => fechaHora(m.registrado_en) },
      { titulo: "Tipo", valor: (m) => TIPOS[m.tipo] ?? m.tipo },
      { titulo: "Detalle", valor: (m) => el("ul", { clase: "detalle" }, m.detalles.map((d) =>
        el("li", {}, `Lote ${d.numero_lote}: ${d.cantidad > 0 ? "+" : ""}${d.cantidad} → física ${d.fisica_resultante}`))) },
      { titulo: "Motivo", valor: (m) => m.motivo_ajuste || "—" },
      { titulo: "Observación", valor: (m) => m.observacion || "—" },
      { titulo: "Reserva", valor: (m) => (m.reserva_id ? `#${m.reserva_id}` : "—") },
      { titulo: "Reservas canceladas", valor: (m) => (m.reservas_canceladas.length ? m.reservas_canceladas.join(", ") : "—") },
      { titulo: "Usuario", valor: (m) => `#${m.usuario_id}` },
    ] }));
  }

  async function cargarExistencias() {
    existencias = await api.get(`/sedes/${Number(sedeId)}/inventario?incluir_agotados=false`);
  }

  async function refrescar() {
    await Promise.all([cargarHistorial(), cargarExistencias()]);
  }

  const resumenRespuesta = (m) => `Movimiento #${m.id} registrado (${TIPOS[m.tipo] ?? m.tipo}).`
    + (m.reservas_canceladas?.length ? ` Reservas canceladas: ${m.reservas_canceladas.join(", ")}.` : "");

  function formularioEntrada() {
    const operacion = crearOperacionIdempotente();
    const lineas = lineasEditables(() => {
      const pres = selector(opcionesPres, { vacio: "Presentación…", requerido: true });
      const fab = selector(opcionesFab, { vacio: "Fabricante…", requerido: true });
      const numero = entrada({ required: true, maxlength: 200 });
      const venc = entrada({ type: "date", required: true });
      const cant = entrada({ type: "number", min: 1, max: 1000000, step: 1, required: true, inputmode: "numeric" });
      return {
        nodo: el("div", { clase: "rejilla" }, campo(idUnico("pres"), "Presentación", pres),
          campo(idUnico("fab"), "Fabricante", fab), campo(idUnico("lote"), "Número de lote", numero),
          campo(idUnico("venc"), "Vencimiento (fecha completa)", venc), campo(idUnico("cant"), "Cantidad", cant)),
        leer: () => ({ presentacion_id: pres.value, fabricante_id: fab.value, numero_lote: numero.value,
          fecha_vencimiento: venc.value, cantidad: cant.value }),
      };
    }, "Añadir línea");
    return formulario({
      titulo: "Registrar entrada",
      campos: [lineas.nodo, campo(idUnico("obs"), "Observación (opcional)", el("textarea", { atributos: { maxlength: 1000, rows: 2, name: "observacion" } }))],
      textoBoton: "Registrar entrada",
      confirmar: () => `¿Registrar la entrada de ${lineas.leer().length} línea(s) en esta sede?`,
      alEnviar: async (form) => {
        const cuerpo = construirEntrada(lineas.leer(), valor(form, "observacion"));
        return registrar(async () => {
          const r = await enviarMovimiento(operacion, `/sedes/${Number(sedeId)}/entradas`, cuerpo);
          form.reset();
          lineas.reiniciar();
          return r;
        }, refrescar, resumenRespuesta);
      },
    });
  }

  function formularioSalida() {
    const operacion = crearOperacionIdempotente();
    const opcionesLote = () => existencias.filter((e) => e.disponible_para_venta > 0)
      .map((e) => ({ valor: e.lote_id, texto: etiquetaExistencia(e) }));
    const lineas = lineasEditables(() => {
      const lote = selector(opcionesLote(), { vacio: "Lote…", requerido: true });
      const cant = entrada({ type: "number", min: 1, max: 1000000, step: 1, required: true, inputmode: "numeric" });
      return {
        nodo: el("div", { clase: "rejilla" }, campo(idUnico("lote"), "Lote real que sale (PN-04)", lote),
          campo(idUnico("cant"), "Cantidad", cant)),
        leer: () => ({ lote_id: lote.value, cantidad: cant.value }),
        fijar: (d) => { lote.value = String(d.lote_id); cant.value = String(d.cantidad); },
      };
    }, "Añadir línea");
    // FEFO: sugerencia del backend (GET /sugerencia-fefo); el operador decide el lote real.
    const zonaFefo = el("div", { atributos: { "aria-live": "polite" } });
    const presFefo = selector(opcionesPres, { vacio: "Presentación…" });
    const cantFefo = entrada({ type: "number", min: 1, max: 1000000, step: 1, inputmode: "numeric" });
    const sugerir = boton("Sugerir lotes (FEFO)", async () => {
      try {
        if (!presFefo.value || !/^\d+$/.test(cantFefo.value)) throw new Error("Indica presentación y cantidad.");
        const s = await api.get(`/sedes/${Number(sedeId)}/sugerencia-fefo?presentacion_id=${Number(presFefo.value)}`
          + `&cantidad=${Number(cantFefo.value)}`);
        const usar = boton("Usar esta sugerencia", async () => {
          lineas.reiniciar(s.lotes.map((l) => ({ lote_id: l.lote_id, cantidad: l.cantidad_sugerida })));
        }, { secundario: true });
        reemplazar(zonaFefo,
          aviso(`Cubre ${s.cantidad_cubierta} de ${s.cantidad_solicitada} unidades.`,
            s.cantidad_cubierta < s.cantidad_solicitada ? "error" : "info"),
          tabla({ titulo: "Sugerencia FEFO", filas: s.lotes, vacio: "No hay lotes vendibles.", columnas: [
            { titulo: "Lote", valor: (l) => l.numero_lote },
            { titulo: "Vencimiento", valor: (l) => fecha(l.fecha_vencimiento) },
            { titulo: "Disponible", valor: (l) => String(l.disponible) },
            { titulo: "Sugerido", valor: (l) => String(l.cantidad_sugerida) },
          ] }), s.lotes.length ? usar : null);
      } catch (error) {
        if (error.estado !== 401) mostrarError(zonaFefo, error);
      }
    }, { secundario: true });
    return formulario({
      titulo: "Registrar salida",
      campos: [
        el("fieldset", { clase: "linea" }, el("legend", {}, "Sugerencia FEFO (opcional)"),
          el("div", { clase: "rejilla" }, campo(idUnico("fefo-pres"), "Presentación", presFefo),
            campo(idUnico("fefo-cant"), "Cantidad", cantFefo)), sugerir, zonaFefo),
        lineas.nodo,
        campo(idUnico("obs"), "Observación (opcional)", el("textarea", { atributos: { maxlength: 1000, rows: 2, name: "observacion" } })),
      ],
      textoBoton: "Registrar salida",
      confirmar: () => {
        const total = lineas.leer().reduce((s, l) => s + (Number(l.cantidad) || 0), 0);
        return `¿Registrar la salida de ${total} unidad(es)? Descuenta existencias físicas.`;
      },
      alEnviar: async (form) => {
        const cuerpo = construirSalida(lineas.leer(), valor(form, "observacion"));
        return registrar(async () => {
          const r = await enviarMovimiento(operacion, `/sedes/${Number(sedeId)}/salidas`, cuerpo);
          form.reset();
          lineas.reiniciar();
          reemplazar(zonaFefo);
          return r;
        }, refrescar, resumenRespuesta);
      },
    });
  }

  function formularioAjuste() {
    const operacion = crearOperacionIdempotente();
    const lote = selector(existencias.map((e) => ({ valor: e.lote_id, texto: etiquetaExistencia(e) })),
      { vacio: "Lote…", requerido: true });
    const motivo = selector(MOTIVOS_AJUSTE.map((m) => ({ valor: m.codigo, texto: m.descripcion })),
      { vacio: "Motivo…", requerido: true });
    return formulario({
      titulo: "Registrar ajuste",
      campos: [
        campo(idUnico("lote"), "Lote", lote, "Sobre lotes vencidos o bloqueados solo se admiten ajustes negativos (PN-08.P1)."),
        campo(idUnico("cant"), "Variación (positiva o negativa)", entrada({ type: "number", step: 1, min: -1000000,
          max: 1000000, required: true, name: "cantidad", inputmode: "numeric" })),
        campo(idUnico("motivo"), "Motivo (PN-08)", motivo),
        campo(idUnico("obs"), "Observación", el("textarea", { atributos: { maxlength: 1000, rows: 2, name: "observacion" } }),
          "Obligatoria con el motivo «Otro»."),
        campo(idUnico("reservas"), "Reservas a cancelar (solo pérdidas que afectan unidades reservadas)",
          entrada({ name: "reservas", inputmode: "numeric", pattern: "[0-9, ]*", autocomplete: "off" }),
          "Identificadores separados por comas; se cancelan con motivo PERDIDA_INVENTARIO en la misma transacción."),
      ],
      textoBoton: "Registrar ajuste",
      confirmar: (form) => {
        const cantidad = Number(valor(form, "cantidad"));
        const reservas = valor(form, "reservas").trim();
        if (cantidad >= 0) return `¿Registrar un ajuste de +${cantidad}?`;
        return `¿Registrar una pérdida de ${-cantidad} unidad(es)?${reservas ? ` Se cancelarán las reservas ${reservas}.` : ""}`;
      },
      alEnviar: async (form) => {
        const cuerpo = construirAjuste({ lote_id: lote.value, cantidad: valor(form, "cantidad"), motivo_codigo: motivo.value,
          observacion: valor(form, "observacion"), reservas: valor(form, "reservas") });
        return registrar(async () => {
          const r = await enviarMovimiento(operacion, `/sedes/${Number(sedeId)}/ajustes`, cuerpo);
          form.reset();
          return r;
        }, refrescar, resumenRespuesta);
      },
    });
  }

  const FORMULARIOS = { entrada: formularioEntrada, salida: formularioSalida, ajuste: formularioAjuste };
  const abrir = (tipo) => {
    reemplazar(zonaFormulario, FORMULARIOS[tipo]());
    zonaFormulario.querySelector("select, input")?.focus();
  };

  async function cambiarSede(id) {
    sedeId = id;
    reemplazar(zonaFormulario);
    try {
      await refrescar();
    } catch (error) {
      if (error.estado !== 401) mostrarError(historial, error);
    }
  }

  reemplazar(contenedor, titulo,
    el("div", { clase: "filtros" }, selectorSede(sedes, sedeId, cambiarSede)),
    el("div", { clase: "acciones" },
      boton("Nueva entrada", async () => abrir("entrada")),
      boton("Nueva salida", async () => abrir("salida")),
      boton("Nuevo ajuste", async () => abrir("ajuste"))),
    zonaFormulario, el("h2", {}, "Historial"), historial);
  await cambiarSede(sedeId);
}
