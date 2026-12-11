// StockAlert Cloud, F5-2: flujo de inicio de sesión (lógica sin DOM).
// Pasos: contraseña → (inscripción TOTP | desafío TOTP) → POST /sesiones.
// Reglas:
// - La API de negocio no se usa hasta completar el TOTP: la sesión del servidor
//   solo se crea con un usuario que resolvió el desafío TOTP.
// - Tras crear la sesión (o ante cualquier fallo) se limpia el estado de
//   Firebase en memoria; la sesión del servidor no se toca. Si signOut() falla
//   (tras un reintento), la limpieza NO se da por hecha: el flujo queda
//   inutilizable (`requiereRecarga`) y la vista recarga la página, lo que borra
//   todo el estado en memoria y conserva la cookie de la sesión del servidor.
// - Las referencias al usuario y al secreto TOTP se eliminan al cancelar, al
//   reiniciar, al fallar y al abandonar la vista (que llama a cancelar()).
// - Tras inscribir TOTP hay que volver a iniciar sesión: el token de la
//   inscripción no acredita el segundo factor.
// - La contraseña nunca se guarda: solo se pasa al SDK.
// Las dependencias (firebase, api) se inyectan para poder probar el flujo.

export const PASOS = Object.freeze({
  CREDENCIALES: "credenciales",
  DESAFIO: "desafio",
  INSCRIPCION: "inscripcion",
  REINGRESO: "reingreso",
  COMPLETADO: "completado",
});

const CODIGO_TOTP = /^\d{6}$/;

const MENSAJES_FIREBASE = {
  "auth/invalid-credential": "Correo o contraseña incorrectos.",
  "auth/invalid-login-credentials": "Correo o contraseña incorrectos.",
  "auth/wrong-password": "Correo o contraseña incorrectos.",
  "auth/user-not-found": "Correo o contraseña incorrectos.",
  "auth/invalid-email": "Correo o contraseña incorrectos.",
  "auth/missing-password": "Introduce la contraseña.",
  "auth/user-disabled": "No fue posible iniciar sesión con esta cuenta.",
  "auth/too-many-requests": "Demasiados intentos. Espera unos minutos e inténtalo de nuevo.",
  "auth/network-request-failed": "No se pudo contactar con el servicio de identidad.",
  "auth/invalid-verification-code": "Código TOTP incorrecto o caducado.",
  "auth/totp-challenge-timeout": "El desafío caducó. Inicia sesión de nuevo.",
  "auth/code-expired": "El código caducó. Inicia sesión de nuevo.",
  "auth/unverified-email": "Debes verificar tu correo antes de inscribir TOTP. Contacta con el administrador.",
  "auth/requires-recent-login": "Inicia sesión de nuevo para continuar.",
  "auth/user-token-expired": "Inicia sesión de nuevo para continuar.",
  "auth/operation-not-allowed": "El método de autenticación no está habilitado. Contacta con el administrador.",
  "auth/unsupported-first-factor": "El método de autenticación no está habilitado. Contacta con el administrador.",
};

export class ErrorAutenticacion extends Error {
  constructor(mensaje, codigo = "AUTENTICACION_FALLIDA") {
    super(mensaje);
    this.name = "ErrorAutenticacion";
    this.codigo = codigo;
  }
}

/** Mensaje seguro para la interfaz: nunca detalles internos ni del SDK. */
export function mensajeSeguro(error) {
  if (error instanceof ErrorAutenticacion) return error.message;
  if (error && typeof error.code === "string" && Object.hasOwn(MENSAJES_FIREBASE, error.code)) {
    return MENSAJES_FIREBASE[error.code];
  }
  // ErrorApi: los mensajes del backend (ErrorLeer) están pensados para el usuario.
  if (error && error.name === "ErrorApi" && typeof error.message === "string" && error.message) {
    return error.message;
  }
  return "No fue posible iniciar sesión. Inténtalo de nuevo.";
}

export function crearFlujoAutenticacion({ firebase, api }) {
  let paso = PASOS.CREDENCIALES;
  let pendiente = null; // { resolver, hint } | { usuario, secreto }
  let requiereRecarga = false;

  /** Descarta referencias y cierra Firebase. Devuelve true solo si signOut() se confirmó. */
  async function limpiar() {
    pendiente = null;
    for (let intento = 0; intento < 2; intento += 1) {
      try {
        await firebase.cerrar();
        return true;
      } catch {
        // se reintenta una vez
      }
    }
    requiereRecarga = true;
    return false;
  }

  function exigirUtilizable() {
    if (requiereRecarga) {
      throw new ErrorAutenticacion("Recarga la página para iniciar sesión de nuevo.", "RECARGA_REQUERIDA");
    }
  }

  async function fallar(error, siguiente = PASOS.CREDENCIALES) {
    await limpiar();
    paso = siguiente;
    throw error instanceof ErrorAutenticacion ? error : new ErrorAutenticacion(mensajeSeguro(error),
      error && (error.codigo || error.code) ? String(error.codigo || error.code) : undefined);
  }

  function exigirCodigo(codigo) {
    const limpio = String(codigo ?? "").replace(/\s+/g, "");
    if (!CODIGO_TOTP.test(limpio)) throw new ErrorAutenticacion("El código TOTP tiene 6 dígitos.", "CODIGO_INVALIDO");
    return limpio;
  }

  function exigirPaso(esperado) {
    if (paso !== esperado || pendiente === null) {
      throw new ErrorAutenticacion("Inicia sesión de nuevo.", "PASO_INVALIDO");
    }
  }

  return {
    get paso() {
      return paso;
    },

    /** true si no se pudo confirmar la limpieza de Firebase: hay que recargar la página. */
    get requiereRecarga() {
      return requiereRecarga;
    },

    /** true mientras se conserva un usuario, desafío o secreto pendiente. */
    get tienePendiente() {
      return pendiente !== null;
    },

    /** Primer factor. Devuelve el siguiente paso (DESAFIO o INSCRIPCION). */
    async iniciar(correo, contrasena) {
      await limpiar();
      paso = PASOS.CREDENCIALES;
      exigirUtilizable();
      if (!correo || !contrasena) throw new ErrorAutenticacion("Introduce el correo y la contraseña.", "DATOS_INCOMPLETOS");
      let resultado;
      try {
        resultado = await firebase.iniciarConContrasena(String(correo).trim(), String(contrasena));
      } catch (error) {
        return fallar(error);
      }
      if (resultado.tipo === "desafio") {
        if (!resultado.hint) {
          return fallar(new ErrorAutenticacion("La cuenta no tiene TOTP como segundo factor. Contacta con el administrador.",
            "FACTOR_NO_ADMITIDO"));
        }
        pendiente = { resolver: resultado.resolver, hint: resultado.hint };
        paso = PASOS.DESAFIO;
        return paso;
      }
      if (resultado.factores > 0) {
        // Con factores inscritos, Firebase siempre exige el desafío: no se acepta otro camino.
        return fallar(new ErrorAutenticacion("No fue posible completar el segundo factor.", "MFA_INCONSISTENTE"));
      }
      pendiente = { usuario: resultado.usuario, secreto: null };
      paso = PASOS.INSCRIPCION;
      return paso;
    },

    /** Inscripción inicial: devuelve { clave, uri } para la aplicación autenticadora. */
    async prepararInscripcion() {
      exigirUtilizable();
      exigirPaso(PASOS.INSCRIPCION);
      try {
        const { secreto, clave, uri } = await firebase.generarSecretoTotp(pendiente.usuario);
        pendiente.secreto = secreto;
        return { clave, uri };
      } catch (error) {
        return fallar(error);
      }
    },

    /** Confirma la inscripción. Después hay que iniciar sesión de nuevo (REINGRESO). */
    async confirmarInscripcion(codigo) {
      exigirUtilizable();
      exigirPaso(PASOS.INSCRIPCION);
      const limpio = exigirCodigo(codigo);
      if (!pendiente.secreto) throw new ErrorAutenticacion("Genera primero la clave TOTP.", "PASO_INVALIDO");
      try {
        await firebase.confirmarInscripcionTotp(pendiente.usuario, pendiente.secreto, limpio);
      } catch (error) {
        if (error && error.code === "auth/invalid-verification-code") {
          throw new ErrorAutenticacion(mensajeSeguro(error), error.code); // se puede reintentar el código
        }
        return fallar(error);
      }
      await limpiar();
      paso = PASOS.REINGRESO;
      return paso;
    },

    /** Desafío TOTP y creación de la sesión del servidor. */
    async verificarDesafio(codigo) {
      exigirUtilizable();
      exigirPaso(PASOS.DESAFIO);
      const limpio = exigirCodigo(codigo);
      let usuario;
      try {
        usuario = await firebase.resolverDesafio(pendiente.resolver, pendiente.hint, limpio);
      } catch (error) {
        if (error && error.code === "auth/invalid-verification-code") {
          throw new ErrorAutenticacion(mensajeSeguro(error), error.code);
        }
        return fallar(error);
      }
      let sesion;
      try {
        const token = await firebase.obtenerIdToken(usuario);
        sesion = await api.post("/sesiones", undefined, { cabeceras: { Authorization: `Bearer ${token}` } });
      } catch (error) {
        return fallar(error);
      }
      usuario = null;
      // La sesión del servidor ya existe: un fallo de signOut() no la invalida;
      // solo marca requiereRecarga para que la vista recargue la página.
      await limpiar();
      paso = PASOS.COMPLETADO;
      return sesion;
    },

    async cancelar() {
      await limpiar();
      paso = PASOS.CREDENCIALES;
    },
  };
}
