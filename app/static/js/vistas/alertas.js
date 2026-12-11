// StockAlert Cloud, F5-5: alertas de stock mínimo y vencimiento por sede
// (GET /sedes/{id}/alertas) y umbrales (GET/PUT /sedes/{id}/umbrales).
// Lectura: administrador o el operador de la sede. Umbrales: solo el
// administrador global (el backend lo exige). Alertas solo en la aplicación (PN-10).
import { api } from "../api.js";
import {
  aviso, campo, catalogoBasico, entrada, formulario, mostrarError, selector, selectorSede, sedesPermitidas, tabla, valor,
} from "../componentes.js";
import { el, fechaHora, reemplazar } from "../dom.js";
import { esAdministrador, usuarioActual } from "../estado.js";
import { registrar } from "../escritura.js";
import { construirUmbral, ESTADOS_ALERTA, resumenAlerta, TEXTO_RESULTADO_ALERTA, TIPOS_ALERTA } from "../alertas-datos.js";

export async function vistaAlertas(contenedor) {
  const titulo = el("h1", {}, "Alertas y umbrales");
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
  const etiquetas = new Map(catalogo.presentaciones.map((p) => [p.id, catalogo.etiquetaPresentacion(p)]));
  const filtroEstado = selector(ESTADOS_ALERTA, { vacio: "Todos los estados", valor: "ABIERTA" });
  const filtroTipo = selector(TIPOS_ALERTA, { vacio: "Todos los tipos" });
  const zonaAlertas = el("div", { atributos: { "aria-live": "polite" } });
  const zonaUmbrales = el("div", { atributos: { "aria-live": "polite" } });

  async function recargarAlertas() {
    const p = new URLSearchParams({ limite: "200" });
    if (filtroEstado.value) p.set("estado", filtroEstado.value);
    if (filtroTipo.value) p.set("tipo", filtroTipo.value);
    const alertas = await api.get(`/sedes/${Number(sedeId)}/alertas?${p}`);
    reemplazar(zonaAlertas, tabla({
      titulo: "Alertas",
      columnas: [
        { titulo: "Tipo", valor: (a) => TIPOS_ALERTA.find((t) => t.valor === a.tipo)?.texto ?? a.tipo },
        { titulo: "Estado", valor: (a) => el("span", { clase: `estado estado--${a.estado === "ABIERTA" ? "vencido" : "vigente"}` }, a.estado) },
        { titulo: "Presentación", valor: (a) => (a.presentacion_id ? etiquetas.get(a.presentacion_id) ?? a.presentacion_id : "—") },
        { titulo: "Lote", valor: (a) => (a.lote_id ? `#${a.lote_id}` : "—") },
        { titulo: "Detalle", valor: resumenAlerta },
        { titulo: "Abierta", valor: (a) => fechaHora(a.abierta_en) },
        { titulo: "Cerrada", valor: (a) => (a.cerrada_en ? fechaHora(a.cerrada_en) : "—") },
      ],
      filas: alertas,
      vacio: "No hay alertas con estos filtros.",
    }));
  }

  async function recargarUmbrales() {
    const umbrales = await api.get(`/sedes/${Number(sedeId)}/umbrales`);
    reemplazar(zonaUmbrales, tabla({
      titulo: "Umbrales de stock mínimo",
      columnas: [
        { titulo: "Presentación", valor: (u) => etiquetas.get(u.presentacion_id) ?? u.presentacion_id },
        { titulo: "Cantidad mínima", valor: (u) => u.cantidad_minima },
        { titulo: "Actualizado", valor: (u) => fechaHora(u.actualizado_en) },
      ],
      filas: umbrales,
      vacio: "Esta sede no tiene umbrales definidos.",
    }));
  }

  async function cargar() {
    for (const [zona, fn] of [[zonaAlertas, recargarAlertas], [zonaUmbrales, recargarUmbrales]]) {
      reemplazar(zona, el("p", { clase: "cargando" }, "Cargando…"));
      try { await fn(); } catch (error) { if (error.estado !== 401) mostrarError(zona, error); }
    }
  }
  for (const f of [filtroEstado, filtroTipo]) {
    f.addEventListener("change", async () => {
      try { await recargarAlertas(); } catch (error) { if (error.estado !== 401) mostrarError(zonaAlertas, error); }
    });
  }

  const presUmbral = selector(catalogo.presentaciones.filter((p) => p.activa)
    .map((p) => ({ valor: p.id, texto: etiquetas.get(p.id) })), { vacio: "Elige una presentación", requerido: true });
  const formUmbral = esAdministrador() ? formulario({
    titulo: "Fijar umbral",
    campos: [
      campo("umbral-presentacion", "Presentación", presUmbral),
      campo("umbral-cantidad", "Cantidad mínima", entrada({ name: "cantidad_minima", type: "number", min: 0,
        max: 1000000, step: 1, required: true }), "Se compara con la cantidad disponible para venta de la sede."),
    ],
    textoBoton: "Guardar umbral",
    confirmar: () => "¿Guardar el umbral? La alerta de stock mínimo se reevalúa al instante.",
    alEnviar: async (form) => {
      if (!presUmbral.value) throw new Error("Elige una presentación.");
      const cuerpo = construirUmbral(valor(form, "cantidad_minima"));
      const ruta = `/sedes/${Number(sedeId)}/umbrales/${Number(presUmbral.value)}`;
      return registrar(async () => {
        const r = await api.put(ruta, cuerpo);
        form.reset();
        return r;
      }, async () => { await recargarUmbrales(); await recargarAlertas(); },
      (r) => `Umbral guardado: mínimo ${r.cantidad_minima}, disponible ${r.disponible}; ${TEXTO_RESULTADO_ALERTA[r.alerta] ?? r.alerta}.`);
    },
  }) : aviso("Solo el administrador global define los umbrales.");

  reemplazar(contenedor, titulo,
    selectorSede(sedes, sedeId, (id) => { sedeId = id; cargar(); }),
    aviso("Las alertas se generan automáticamente y se muestran solo en la aplicación (PN-10). "
      + "Se cierran solas cuando la condición desaparece."),
    el("div", { clase: "filtros" }, campo("alerta-estado", "Estado", filtroEstado), campo("alerta-tipo", "Tipo", filtroTipo)),
    zonaAlertas, el("h2", {}, "Umbrales"), formUmbral, zonaUmbrales);
  await cargar();
}
