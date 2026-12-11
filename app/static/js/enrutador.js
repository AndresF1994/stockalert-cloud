// StockAlert Cloud, F5-1: navegación por hash (#/ruta).

export function rutaActual() {
  const hash = window.location.hash || "";
  if (!hash.startsWith("#/")) return "/";
  const ruta = hash.slice(1).split("?")[0];
  return ruta === "" ? "/" : ruta;
}

/**
 * `rutas`: { "/inicio": vista, ... }. Cada vista recibe el contenedor principal.
 * `resolver(ruta)` puede redirigir (p. ej. sin sesión) devolviendo otra ruta.
 */
export function crearEnrutador({ contenedor, rutas, porDefecto, noEncontrada, resolver = (r) => r }) {
  async function mostrar() {
    let ruta = rutaActual();
    if (ruta === "/") ruta = porDefecto;
    ruta = resolver(ruta);
    const vista = Object.hasOwn(rutas, ruta) ? rutas[ruta] : noEncontrada;
    await vista(contenedor);
    document.dispatchEvent(new CustomEvent("stockalert:vista", { detail: { ruta } }));
    contenedor.focus({ preventScroll: true });
  }

  return {
    iniciar() {
      window.addEventListener("hashchange", mostrar);
      return mostrar();
    },
    mostrar,
    ir(ruta) {
      if (rutaActual() === ruta) return mostrar();
      window.location.hash = `#${ruta}`;
      return undefined;
    },
  };
}
