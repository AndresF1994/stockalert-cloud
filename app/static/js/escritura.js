// StockAlert Cloud, F5-3: separa el resultado de una escritura del de la
// actualización posterior de la vista.
// - Si la escritura falla, el error se propaga (el formulario lo muestra y la
//   misma operación puede reintentarse con su Idempotency-Key).
// - Si la escritura tiene éxito pero falla la recarga, la operación SE CONFIRMA
//   (con su identificador) y se ofrece reintentar SOLO la recarga: nunca se
//   repite la escritura.

/**
 * `escribir()`: hace la escritura y limpia el formulario (se llama una sola vez).
 * `actualizar()`: recarga los datos de la vista.
 * `mensaje(resultado)`: texto de confirmación.
 * Devuelve el texto si todo fue bien, o
 * { mensaje, errorActualizacion, reintentar } si la escritura se registró pero
 * la recarga falló.
 */
export async function registrar(escribir, actualizar, mensaje) {
  const resultado = await escribir();
  const texto = mensaje(resultado);
  try {
    await actualizar();
    return texto;
  } catch (error) {
    return { mensaje: texto, errorActualizacion: error, reintentar: actualizar };
  }
}
