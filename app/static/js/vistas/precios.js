// StockAlert Cloud: precios de venta por presentación (GET /precios y PUT /precios/{id}).
// Precio único para toda la cadena. Consulta: todos los empleados. Fijar o
// cambiar: solo el administrador global (el backend lo exige).
import { api } from "../api.js";
import { aviso, campo, catalogoBasico, entrada, formulario, mostrarError, selector, tabla, valor } from "../componentes.js";
import { el, fechaHora, reemplazar } from "../dom.js";
import { esAdministrador } from "../estado.js";
import { registrar } from "../escritura.js";
import { construirPrecio, formatearDiferencia, formatearPrecio, mensajePrecioGuardado, textoCompetencia }
  from "../precios-datos.js";

function distintivoAlerta(competencia) {
  if (!competencia) return "—";
  return competencia.alerta
    ? el("span", { clase: "estado estado--vencido" }, "⚠ Por encima de la competencia")
    : el("span", { clase: "estado" }, "OK");
}

export async function vistaPrecios(contenedor) {
  const titulo = el("h1", {}, "Precios de venta");
  reemplazar(contenedor, titulo, el("p", { clase: "cargando" }, "Cargando…"));
  let catalogo;
  try {
    catalogo = await catalogoBasico();
  } catch (error) {
    if (error.estado !== 401) reemplazar(contenedor, titulo, aviso(error.message, "error"));
    return;
  }
  const etiquetas = new Map(catalogo.presentaciones.map((p) => [p.id, catalogo.etiquetaPresentacion(p)]));
  const zonaPrecios = el("div", { atributos: { "aria-live": "polite" } });

  async function recargarPrecios() {
    const precios = new Map((await api.get("/precios")).map((p) => [p.presentacion_id, p]));
    reemplazar(zonaPrecios, tabla({
      titulo: "Precios vigentes",
      columnas: [
        { titulo: "Presentación", valor: (p) => etiquetas.get(p.id) ?? p.id },
        { titulo: "Precio", valor: (p) => formatearPrecio(precios.get(p.id)?.precio_cop) },
        { titulo: "Actualizado", valor: (p) => (precios.has(p.id) ? fechaHora(precios.get(p.id).actualizado_en) : "Sin precio") },
        { titulo: "Mejor precio competencia", valor: (p) => textoCompetencia(precios.get(p.id)?.competencia) },
        { titulo: "Diferencia", valor: (p) => formatearDiferencia(precios.get(p.id)?.competencia) },
        { titulo: "Alerta", valor: (p) => distintivoAlerta(precios.get(p.id)?.competencia) },
      ],
      filas: catalogo.presentaciones,
      vacio: "No hay presentaciones en el catálogo.",
    }));
  }

  async function cargar() {
    reemplazar(zonaPrecios, el("p", { clase: "cargando" }, "Cargando…"));
    try { await recargarPrecios(); } catch (error) { if (error.estado !== 401) mostrarError(zonaPrecios, error); }
  }

  const presPrecio = selector(catalogo.presentaciones.map((p) => ({ valor: p.id, texto: etiquetas.get(p.id) })),
    { vacio: "Elige una presentación", requerido: true });
  const formPrecio = esAdministrador() ? formulario({
    titulo: "Fijar precio",
    campos: [
      campo("precio-presentacion", "Presentación", presPrecio),
      campo("precio-valor", "Precio de venta (COP)", entrada({ name: "precio_cop", type: "number", min: 1,
        max: 100000000, step: 1, required: true }), "Pesos enteros. El mismo precio aplica en las tres sedes."),
    ],
    textoBoton: "Guardar precio",
    confirmar: () => "¿Guardar el precio? Aplica a toda la cadena y queda registrado en la auditoría.",
    alEnviar: async (form) => {
      if (!presPrecio.value) throw new Error("Elige una presentación.");
      const cuerpo = construirPrecio(valor(form, "precio_cop"));
      const ruta = `/precios/${Number(presPrecio.value)}`;
      return registrar(async () => {
        const r = await api.put(ruta, cuerpo);
        form.reset();
        return r;
      }, recargarPrecios, mensajePrecioGuardado);
    },
  }) : aviso("Solo el administrador global define los precios.");

  reemplazar(contenedor, titulo,
    aviso("Precio único para las tres sedes de la cadena. Los precios de la competencia los extrae "
      + "la IA (Gemini) de páginas de competidores simulados; hay alerta si tu precio supera al más bajo "
      + "por encima del umbral configurado."),
    formPrecio, zonaPrecios);
  await cargar();
}
