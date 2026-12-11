// StockAlert Cloud, F5-2: inicio de sesión con Identity Platform y TOTP.
// La vista solo pinta formularios; la lógica vive en flujo-autenticacion.js.
import { api } from "../api.js";
import { conBotonOcupado, el, reemplazar } from "../dom.js";
import { crearFlujoAutenticacion, mensajeSeguro, PASOS } from "../flujo-autenticacion.js";

let flujoPromesa = null;

/** Recarga la página: borra todo el estado en memoria (incluido Firebase) y
 * conserva la cookie de la sesión del servidor. */
function recargar() {
  window.location.reload();
}

// Abandonar la página descarta cualquier usuario o secreto TOTP pendiente.
window.addEventListener("pagehide", () => {
  flujoPromesa?.then((flujo) => flujo.cancelar()).catch(() => {});
});

/** Carga la configuración pública y el SDK solo cuando hace falta iniciar sesión. */
function obtenerFlujo() {
  if (flujoPromesa === null) {
    flujoPromesa = (async () => {
      const configuracion = await api.get("/configuracion-frontend");
      const { crearAdaptadorFirebase } = await import("../firebase.js");
      return crearFlujoAutenticacion({ firebase: crearAdaptadorFirebase(configuracion), api });
    })();
    flujoPromesa.catch(() => {
      flujoPromesa = null; // permitir reintentar
    });
  }
  return flujoPromesa;
}

function aviso(texto, tipo = "info") {
  if (!texto) return null;
  return el("p", { clase: tipo === "error" ? "aviso aviso--error" : "aviso",
    atributos: { role: tipo === "error" ? "alert" : "status" } }, texto);
}

function campo(id, etiqueta, atributos) {
  return el("div", { clase: "campo" },
    el("label", { atributos: { for: id } }, etiqueta),
    el("input", { atributos: { id, name: id, required: true, ...atributos } }));
}

function campoCodigo() {
  return campo("codigo-totp", "Código de la aplicación autenticadora", {
    type: "text", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9]{6}",
    maxlength: 6, minlength: 6, spellcheck: "false",
  });
}

function formulario(titulo, campos, textoBoton, alEnviar, extra = [], alFallar = () => {}) {
  const boton = el("button", { clase: "boton", atributos: { type: "submit" } }, textoBoton);
  const zonaError = el("div", { atributos: { "aria-live": "assertive" } });
  const form = el("form", { clase: "tarjeta formulario", atributos: { "aria-labelledby": "titulo-formulario" } },
    el("h2", { atributos: { id: "titulo-formulario" } }, titulo), zonaError, ...campos,
    el("div", { clase: "acciones" }, boton, ...extra));
  form.addEventListener("submit", async (evento) => {
    evento.preventDefault();
    reemplazar(zonaError);
    try {
      await conBotonOcupado(boton, () => alEnviar(form));
    } catch (error) {
      reemplazar(zonaError, aviso(mensajeSeguro(error), "error"));
      alFallar(error);
    }
  });
  return form;
}

/**
 * Crea la vista. `alCompletar()` se llama tras crear la sesión del servidor.
 * `mensajeInicial()` devuelve un aviso opcional (p. ej. sesión caducada).
 */
export function crearVistaInicioSesion({ alCompletar, mensajeInicial = () => null }) {
  return async function vistaInicioSesion(contenedor) {
    const titulo = el("h1", {}, "Iniciar sesión");
    reemplazar(contenedor, titulo, el("p", { clase: "cargando" }, "Preparando el inicio de sesión…"));
    let flujo;
    try {
      flujo = await obtenerFlujo();
    } catch {
      reemplazar(contenedor, titulo,
        aviso("El inicio de sesión no está disponible en este entorno. Inténtalo más tarde.", "error"));
      return;
    }

    // Entrar (o volver) a la vista reinicia el flujo: descarta referencias a un
    // usuario, desafío o secreto TOTP de un intento abandonado.
    await flujo.cancelar();
    if (flujo.requiereRecarga) {
      recargar();
      return;
    }

    const cancelar = () => {
      const boton = el("button", { clase: "boton boton--secundario", atributos: { type: "button" } }, "Cancelar");
      boton.addEventListener("click", async () => {
        await flujo.cancelar();
        if (flujo.requiereRecarga) recargar();
        else pintarCredenciales(null);
      });
      return boton;
    };

    function pintarCredenciales(mensaje) {
      reemplazar(contenedor, titulo, aviso(mensaje), formulario("Correo y contraseña", [
        campo("correo", "Correo corporativo", { type: "email", autocomplete: "username", autocapitalize: "none",
          spellcheck: "false" }),
        campo("contrasena", "Contraseña", { type: "password", autocomplete: "current-password" }),
      ], "Continuar", async (form) => {
        const correo = form.elements.namedItem("correo").value;
        const entradaContrasena = form.elements.namedItem("contrasena");
        const contrasena = entradaContrasena.value;
        entradaContrasena.value = ""; // la contraseña no permanece en el DOM
        const paso = await flujo.iniciar(correo, contrasena);
        if (paso === PASOS.DESAFIO) pintarDesafio();
        else if (paso === PASOS.INSCRIPCION) pintarInscripcion();
      }));
      contenedor.querySelector("input")?.focus();
    }

    // Si el flujo volvió al primer paso (fallo no recuperable), se pide de nuevo
    // la contraseña; si no se pudo limpiar Firebase, se recarga la página.
    const volverSiReiniciado = (error) => {
      if (flujo.requiereRecarga) recargar();
      else if (flujo.paso === PASOS.CREDENCIALES) pintarCredenciales(mensajeSeguro(error));
    };

    function pintarDesafio() {
      reemplazar(contenedor, titulo, formulario("Verificación en dos pasos", [
        el("p", {}, "Introduce el código de 6 dígitos de tu aplicación autenticadora."),
        campoCodigo(),
      ], "Verificar", async (form) => {
        await flujo.verificarDesafio(form.elements.namedItem("codigo-totp").value);
        // Sesión del servidor creada. Si Firebase no se pudo limpiar, recargar
        // conserva la cookie y descarta el estado en memoria.
        if (flujo.requiereRecarga) {
          window.location.hash = "#/inicio";
          recargar();
          return;
        }
        await alCompletar();
      }, [cancelar()], volverSiReiniciado));
      contenedor.querySelector("input")?.focus();
    }

    function pintarInscripcion() {
      const zonaClave = el("div");
      const generar = el("button", { clase: "boton", atributos: { type: "button" } }, "Generar clave TOTP");
      const zonaError = el("div", { atributos: { "aria-live": "assertive" } });
      generar.addEventListener("click", async () => {
        reemplazar(zonaError);
        try {
          const { clave, uri } = await conBotonOcupado(generar, () => flujo.prepararInscripcion());
          generar.hidden = true;
          reemplazar(zonaClave,
            el("p", {}, "Añade esta clave en tu aplicación autenticadora (entrada manual):"),
            el("p", {}, el("code", { clase: "clave-totp" }, clave)),
            el("details", {}, el("summary", {}, "Ver URI otpauth"), el("p", {}, el("code", { clase: "clave-totp" }, uri))),
            formulario("Confirmar inscripción", [campoCodigo()], "Confirmar", async (form) => {
              await flujo.confirmarInscripcion(form.elements.namedItem("codigo-totp").value);
              if (flujo.requiereRecarga) {
                recargar();
                return;
              }
              pintarCredenciales("TOTP inscrito correctamente. Inicia sesión de nuevo con tu contraseña y el código.");
            }, [cancelar()], volverSiReiniciado));
          zonaClave.querySelector("input")?.focus();
        } catch (error) {
          reemplazar(zonaError, aviso(mensajeSeguro(error), "error"));
          volverSiReiniciado(error);
        }
      });
      reemplazar(contenedor, titulo, el("section", { clase: "tarjeta" },
        el("h2", {}, "Inscripción de TOTP"),
        el("p", {}, "Tu cuenta aún no tiene la verificación en dos pasos. Es obligatoria para todos los empleados."),
        zonaError, el("div", { clase: "acciones" }, generar, cancelar()), zonaClave));
    }

    pintarCredenciales(mensajeInicial());
  };
}
