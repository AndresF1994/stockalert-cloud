// StockAlert Cloud, F5-3: claves Idempotency-Key por operación lógica.
// - Una clave nueva por operación; se REUTILIZA si se reintenta exactamente la
//   misma petición (misma ruta y mismo cuerpo), p. ej. tras un fallo de red.
// - Si el cuerpo cambia, la operación es otra: clave nueva.
// - Tras un éxito se descarta: el siguiente envío es otra operación.
// - Mientras hay una petición en curso no se admite otro envío (sin duplicados).

function claveAleatoria() {
  return `f5-${crypto.randomUUID()}`;
}

export class EnvioEnCurso extends Error {
  constructor() {
    super("La operación anterior sigue en curso.");
    this.name = "EnvioEnCurso";
    this.codigo = "ENVIO_EN_CURSO";
  }
}

export function crearOperacionIdempotente(generar = claveAleatoria) {
  let huella = null;
  let clave = null;
  let enCurso = false;

  return {
    get enCurso() {
      return enCurso;
    },

    /** Ejecuta `enviar(clave)`; reutiliza la clave si la petición es idéntica a la fallida. */
    async ejecutar(ruta, cuerpo, enviar) {
      if (enCurso) throw new EnvioEnCurso();
      const nueva = JSON.stringify([ruta, cuerpo]);
      if (nueva !== huella) {
        huella = nueva;
        clave = generar();
      }
      enCurso = true;
      try {
        const resultado = await enviar(clave);
        huella = null;
        clave = null;
        return resultado;
      } finally {
        enCurso = false;
      }
    },
  };
}
