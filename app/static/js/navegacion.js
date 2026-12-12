// StockAlert Cloud, F5-2: navegación según el rol de GET /yo.
// Solo oculta opciones: el backend verifica rol y sede en cada petición.
import { ROLES } from "./estado.js";

export const RUTA_ACCESO = "/acceso";
export const RUTA_SIN_PERMISO = "/sin-permiso";
export const RUTA_INICIO = "/inicio";

export const SECCIONES = Object.freeze([
  { ruta: RUTA_INICIO, texto: "Inicio", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  { ruta: "/sedes", texto: "Sedes", roles: [ROLES.ADMINISTRADOR] },
  { ruta: "/mi-sede", texto: "Mi sede", roles: [ROLES.OPERADOR] },
  // F5-3: el operador solo opera y consulta su sede (el backend lo exige).
  { ruta: "/catalogo", texto: "Catálogo", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  { ruta: "/inventario", texto: "Inventario", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  { ruta: "/movimientos", texto: "Movimientos", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  { ruta: "/reservas", texto: "Reservas", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  { ruta: "/alertas", texto: "Alertas", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  // Precio único por presentación para la cadena: lo consultan todos; lo fija el administrador.
  { ruta: "/precios", texto: "Precios", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
  // F5-6: solo el administrador global (el servicio público y el privado lo exigen).
  { ruta: "/empleados", texto: "Empleados", roles: [ROLES.ADMINISTRADOR] },
  { ruta: "/sesiones", texto: "Mis sesiones", roles: [ROLES.ADMINISTRADOR, ROLES.OPERADOR] },
]);

export function seccionesPara(usuario) {
  if (!usuario) return [];
  return SECCIONES.filter((s) => s.roles.includes(usuario.rol));
}

/** Decide qué ruta se muestra: sin sesión, siempre el acceso; con sesión, solo las de su rol. */
export function resolverRuta(usuario, ruta) {
  if (!usuario) return RUTA_ACCESO;
  if (ruta === RUTA_ACCESO) return RUTA_INICIO;
  const seccion = SECCIONES.find((s) => s.ruta === ruta);
  if (seccion && !seccion.roles.includes(usuario.rol)) return RUTA_SIN_PERMISO;
  return ruta;
}
