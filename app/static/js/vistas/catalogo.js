// StockAlert Cloud, F5-3: catálogo compartido (medicamentos, presentaciones,
// fabricantes y lotes). Lectura para todos; creación solo para el administrador
// (PN-02.P1 provisional: el backend lo exige igualmente).
import { api } from "../api.js";
import {
  aviso, boton, campo, catalogoBasico, entrada, formulario, mostrarError, selector, tabla, valor,
} from "../componentes.js";
import { el, fecha, reemplazar } from "../dom.js";
import { registrar } from "../escritura.js";
import { esAdministrador } from "../estado.js";

const si = (v) => (v ? "Sí" : "No");
const estado = (activo) => (activo ? "Activo" : "Inactivo");

const PESTANAS = [
  { id: "medicamentos", texto: "Medicamentos" },
  { id: "presentaciones", texto: "Presentaciones" },
  { id: "fabricantes", texto: "Fabricantes" },
  { id: "lotes", texto: "Lotes" },
];

async function pestanaMedicamentos(zona) {
  const resultados = el("div");
  const buscar = async (texto) => {
    const medicamentos = await api.get(texto ? `/medicamentos?texto=${encodeURIComponent(texto)}` : "/medicamentos");
    reemplazar(resultados, tabla({ titulo: "Medicamentos", filas: medicamentos, columnas: [
      { titulo: "Nombre", valor: (m) => m.nombre },
      { titulo: "Principio activo", valor: (m) => m.principio_activo },
      { titulo: "Estado", valor: (m) => estado(m.activo) },
    ] }));
  };
  const busqueda = formulario({
    titulo: "Buscar medicamentos",
    campos: [campo("texto", "Nombre o principio activo", entrada({ maxlength: 100, autocomplete: "off" }))],
    textoBoton: "Buscar",
    alEnviar: async (form) => { await buscar(valor(form, "texto").trim()); },
  });
  const crear = esAdministrador() ? formulario({
    titulo: "Nuevo medicamento",
    campos: [
      campo("nombre", "Nombre", entrada({ required: true, maxlength: 200 })),
      campo("principio_activo", "Principio activo", entrada({ required: true, maxlength: 200 })),
    ],
    textoBoton: "Crear medicamento",
    alEnviar: async (form) => {
      const cuerpo = { nombre: valor(form, "nombre").trim(), principio_activo: valor(form, "principio_activo").trim() };
      return registrar(async () => {
        const creado = await api.post("/medicamentos", cuerpo);
        form.reset();
        return creado;
      }, () => buscar(""), (creado) => `Medicamento creado: ${creado.nombre} (#${creado.id}).`);
    },
  }) : null;
  reemplazar(zona, busqueda, resultados, crear);
  await buscar("");
}

async function pestanaPresentaciones(zona) {
  const { medicamentos, presentaciones, etiquetaPresentacion } = await catalogoBasico();
  const resultados = el("div");
  const pintar = (lista) => reemplazar(resultados, tabla({ titulo: "Presentaciones", filas: lista, columnas: [
    { titulo: "Presentación", valor: (p) => etiquetaPresentacion(p) },
    { titulo: "Forma", valor: (p) => p.forma_farmaceutica },
    { titulo: "Unidad", valor: (p) => p.unidad },
    { titulo: "Control especial", valor: (p) => si(p.control_especial) },
    { titulo: "Fórmula", valor: (p) => si(p.requiere_formula) },
    { titulo: "Cadena de frío", valor: (p) => si(p.cadena_frio) },
    { titulo: "Registro", valor: (p) => p.registro_sanitario || "—" },
    { titulo: "Estado", valor: (p) => (p.activa ? "Activa" : "Inactiva") },
  ] }));
  const opcionesMed = medicamentos.map((m) => ({ valor: m.id, texto: m.nombre }));
  const filtro = selector(opcionesMed, { vacio: "Todos los medicamentos" });
  filtro.addEventListener("change", async () => {
    try {
      pintar(await api.get(filtro.value ? `/presentaciones?medicamento_id=${Number(filtro.value)}` : "/presentaciones"));
    } catch (error) {
      mostrarError(resultados, error);
    }
  });
  const casilla = (id, texto) => el("div", { clase: "campo campo--casilla" },
    el("input", { atributos: { type: "checkbox", id, name: id } }), el("label", { atributos: { for: id } }, texto));
  const crear = esAdministrador() ? formulario({
    titulo: "Nueva presentación",
    campos: [
      campo("medicamento_id", "Medicamento", selector(opcionesMed, { vacio: "Selecciona…", requerido: true })),
      campo("descripcion", "Descripción", entrada({ required: true, maxlength: 200 })),
      campo("forma_farmaceutica", "Forma farmacéutica", entrada({ required: true, maxlength: 200 })),
      campo("concentracion", "Concentración", entrada({ required: true, maxlength: 200 })),
      campo("unidad", "Unidad (p. ej. caja, frasco)", entrada({ required: true, maxlength: 200 })),
      campo("registro_sanitario", "Registro sanitario (opcional)", entrada({ maxlength: 60 })),
      casilla("control_especial", "Control especial (excluido de movimientos y reservas, PN-09)"),
      casilla("requiere_formula", "Requiere fórmula"),
      casilla("cadena_frio", "Cadena de frío (excluida de venta y reservas, PN-09.P1)"),
    ],
    textoBoton: "Crear presentación",
    alEnviar: async (form) => {
      const marcado = (n) => form.elements.namedItem(n).checked;
      const cuerpo = {
        medicamento_id: Number(valor(form, "medicamento_id")),
        descripcion: valor(form, "descripcion").trim(),
        forma_farmaceutica: valor(form, "forma_farmaceutica").trim(),
        concentracion: valor(form, "concentracion").trim(),
        unidad: valor(form, "unidad").trim(),
        registro_sanitario: valor(form, "registro_sanitario").trim() || null,
        control_especial: marcado("control_especial"),
        requiere_formula: marcado("requiere_formula"),
        cadena_frio: marcado("cadena_frio"),
      };
      return registrar(async () => {
        const creada = await api.post("/presentaciones", cuerpo);
        form.reset();
        return creada;
      }, async () => pintar(await api.get("/presentaciones")),
      (creada) => `Presentación creada: ${creada.descripcion} (#${creada.id}).`);
    },
  }) : null;
  reemplazar(zona, campo("filtro-medicamento", "Filtrar por medicamento", filtro), resultados, crear);
  pintar(presentaciones);
}

async function pestanaFabricantes(zona) {
  const resultados = el("div");
  const pintar = async () => reemplazar(resultados, tabla({ titulo: "Fabricantes", filas: await api.get("/fabricantes"),
    columnas: [{ titulo: "Nombre", valor: (f) => f.nombre }, { titulo: "Estado", valor: (f) => estado(f.activo) }] }));
  const crear = esAdministrador() ? formulario({
    titulo: "Nuevo fabricante",
    campos: [campo("nombre", "Nombre", entrada({ required: true, maxlength: 200 }))],
    textoBoton: "Crear fabricante",
    alEnviar: async (form) => {
      const cuerpo = { nombre: valor(form, "nombre").trim() };
      return registrar(async () => {
        const creado = await api.post("/fabricantes", cuerpo);
        form.reset();
        return creado;
      }, pintar, (creado) => `Fabricante creado: ${creado.nombre} (#${creado.id}).`);
    },
  }) : null;
  reemplazar(zona, resultados, crear);
  await pintar();
}

async function pestanaLotes(zona) {
  const { presentaciones, fabricantes, etiquetaPresentacion } = await catalogoBasico();
  const nombrePres = new Map(presentaciones.map((p) => [p.id, etiquetaPresentacion(p)]));
  const nombreFab = new Map(fabricantes.map((f) => [f.id, f.nombre]));
  const resultados = el("div");
  const filtro = selector(presentaciones.map((p) => ({ valor: p.id, texto: etiquetaPresentacion(p) })),
    { vacio: "Todas las presentaciones" });
  const pintar = async () => {
    const ruta = filtro.value ? `/lotes?presentacion_id=${Number(filtro.value)}` : "/lotes";
    reemplazar(resultados, tabla({ titulo: "Lotes", filas: await api.get(ruta), columnas: [
      { titulo: "Lote", valor: (l) => l.numero },
      { titulo: "Presentación", valor: (l) => nombrePres.get(l.presentacion_id) ?? String(l.presentacion_id) },
      { titulo: "Fabricante", valor: (l) => nombreFab.get(l.fabricante_id) ?? String(l.fabricante_id) },
      { titulo: "Vencimiento", valor: (l) => fecha(l.fecha_vencimiento) },
      { titulo: "Vencido", valor: (l) => si(l.vencido) },
    ] }));
  };
  filtro.addEventListener("change", () => pintar().catch((e) => mostrarError(resultados, e)));
  reemplazar(zona, campo("filtro-presentacion", "Filtrar por presentación", filtro), resultados,
    aviso("Los lotes nuevos se registran con una entrada de inventario (Movimientos)."));
  await pintar();
}

const VISTAS = { medicamentos: pestanaMedicamentos, presentaciones: pestanaPresentaciones,
  fabricantes: pestanaFabricantes, lotes: pestanaLotes };

export async function vistaCatalogo(contenedor) {
  const zona = el("div", { atributos: { "aria-live": "polite" } });
  const pestanas = el("div", { clase: "pestanas", atributos: { role: "group", "aria-label": "Secciones del catálogo" } });
  const abrir = async (id) => {
    for (const b of pestanas.children) b.setAttribute("aria-pressed", String(b.dataset.pestana === id));
    reemplazar(zona, el("p", { clase: "cargando" }, "Cargando…"));
    try {
      await VISTAS[id](zona);
    } catch (error) {
      if (error && error.estado === 401) return;
      mostrarError(zona, error);
    }
  };
  reemplazar(pestanas, PESTANAS.map((p) => {
    const b = boton(p.texto, () => abrir(p.id), { secundario: true });
    b.dataset.pestana = p.id;
    return b;
  }));
  reemplazar(contenedor, el("h1", {}, "Catálogo"),
    esAdministrador() ? null : aviso("Consulta del catálogo. Solo el administrador crea elementos (PN-02.P1)."),
    pestanas, zona);
  await abrir("medicamentos");
}
