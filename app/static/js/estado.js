// StockAlert Cloud, F5-1: estado mínimo de la aplicación (en memoria).
// Solo identidad no secreta de GET /yo; nada se persiste en el navegador.

let usuario = null;

export const ROLES = Object.freeze({ ADMINISTRADOR: "ADMINISTRADOR", OPERADOR: "OPERADOR" });

export function usuarioActual() {
  return usuario;
}

export function fijarUsuario(datos) {
  usuario = datos ? Object.freeze({ ...datos }) : null;
}

export function esAdministrador() {
  return usuario !== null && usuario.rol === ROLES.ADMINISTRADOR;
}
