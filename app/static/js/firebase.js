// StockAlert Cloud, F5-2: adaptador del SDK web de Firebase (13.5.0, modular).
// - El SDK se sirve desde ../vendor/ sin modificar (hash verificado en las pruebas).
// - initializeAuth con inMemoryPersistence y SIN popupRedirectResolver: no guarda
//   tokens en IndexedDB, localStorage ni sessionStorage y no carga scripts ni
//   iframes externos.
// - El resto de la aplicación solo usa este adaptador (inyectado en el flujo).
import { initializeApp } from "../vendor/firebase/13.5.0/firebase-app.js";
import {
  getMultiFactorResolver,
  inMemoryPersistence,
  initializeAuth,
  multiFactor,
  signInWithEmailAndPassword,
  signOut,
  TotpMultiFactorGenerator,
} from "../vendor/firebase/13.5.0/firebase-auth.js";

const NOMBRE_APP = "stockalert";
const EMISOR_TOTP = "StockAlert Cloud";

export function crearAdaptadorFirebase(configuracion) {
  const app = initializeApp({
    apiKey: configuracion.api_key,
    authDomain: configuracion.auth_domain,
    projectId: configuracion.project_id,
  }, NOMBRE_APP);
  const auth = initializeAuth(app, { persistence: inMemoryPersistence });
  auth.languageCode = "es";

  return {
    /** Primer factor. Devuelve { tipo: "desafio", resolver, hint } o { tipo: "sin-mfa", usuario }. */
    async iniciarConContrasena(correo, contrasena) {
      try {
        const credencial = await signInWithEmailAndPassword(auth, correo, contrasena);
        const inscritos = multiFactor(credencial.user).enrolledFactors;
        return { tipo: "sin-mfa", usuario: credencial.user, factores: inscritos.length };
      } catch (error) {
        if (error && error.code === "auth/multi-factor-auth-required") {
          const resolver = getMultiFactorResolver(auth, error);
          const hint = resolver.hints.find((h) => h.factorId === TotpMultiFactorGenerator.FACTOR_ID) || null;
          return { tipo: "desafio", resolver, hint };
        }
        throw error;
      }
    },

    /** Segundo factor de un empleado ya inscrito. Devuelve el usuario de Firebase. */
    async resolverDesafio(resolver, hint, codigo) {
      const asercion = TotpMultiFactorGenerator.assertionForSignIn(hint.uid, codigo);
      const credencial = await resolver.resolveSignIn(asercion);
      return credencial.user;
    },

    /** Inscripción inicial: genera el secreto TOTP (solo en memoria). */
    async generarSecretoTotp(usuario) {
      const sesionMfa = await multiFactor(usuario).getSession();
      const secreto = await TotpMultiFactorGenerator.generateSecret(sesionMfa);
      const cuenta = usuario.email || "empleado";
      return { secreto, clave: secreto.secretKey, uri: secreto.generateQrCodeUrl(cuenta, EMISOR_TOTP) };
    },

    async confirmarInscripcionTotp(usuario, secreto, codigo) {
      const asercion = TotpMultiFactorGenerator.assertionForEnrollment(secreto, codigo);
      await multiFactor(usuario).enroll(asercion, EMISOR_TOTP);
    },

    obtenerIdToken(usuario) {
      return usuario.getIdToken();
    },

    /** Limpia el estado de Firebase en memoria (no afecta a la sesión del servidor). */
    cerrar() {
      return signOut(auth);
    },
  };
}
