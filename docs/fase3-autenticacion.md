# Fase 3 — Autenticación con Identity Platform: estado y guía para C4

Documento técnico de la fase 3. Las decisiones aprobadas están en
`docs/01-alcance.md` (§8.9 a §8.11) y en `CLAUDE.md` §5. Lo marcado como
**[POR VERIFICAR]** no se ha comprobado contra la documentación oficial ni con
pruebas y no debe darse por cierto.

## 1. Estado tras C3

Flujo de una petición con `AUTH_MODE=identity_platform`:

```
Authorization: Bearer <ID token>
  → extraer_token_bearer        (app/core/seguridad.py)  un único encabezado, gramática b64token, ≤ 8 KB
  → verificar_token             (app/core/seguridad.py)  delega en el verificador inyectado
      └ VerificadorIdToken.verificar(token) → IdentidadVerificada | TokenRechazado
  → resolver_actor(uid)         (app/services/autorizacion.py)  usuario activo + rol + sede en PostgreSQL
  → Actor                       (mismas reglas PN-02, C1 y D1–D5 que en modo dev)
```

- `X-Usuario-Uid` solo interviene en `AUTH_MODE=dev`.
- Inyección: `create_app(settings, verificador=...)`. `app.state.verificador_token`
  guarda la instancia; si falta, cualquier petición responde 401 (fallo cerrado).
- `create_app` rechaza el arranque en `identity_platform` sin verificador, y
  con un verificador `es_simulado = True` fuera de `ENVIRONMENT=test` o dentro
  de Cloud Run.
- Hoy **no existe verificador real**: ninguna instancia puede arrancar en
  `identity_platform` fuera de las pruebas.

## 2. Contrato que debe cumplir el verificador real (C4)

```python
class VerificadorIdToken(Protocol):
    es_simulado: bool            # False en el verificador real
    def verificar(self, token: str) -> IdentidadVerificada: ...
```

- Devuelve `IdentidadVerificada(uid=..., emitido_en=..., expira_en=...,
  autenticado_en=..., segundo_factor=..., claims_adicionales=...)`. Nunca
  incluye el token.
- Rechazo del token (firma, emisor, audiencia, vigencia, usuario deshabilitado…)
  → `TokenRechazado`, con un mensaje que **no** contenga el token. La API
  responde 401 `invalid_token`.
- Cualquier otra excepción (p. ej. no se pudieron obtener las claves públicas)
  → la API responde 503 `AUTENTICACION_NO_DISPONIBLE` y descarta la excepción.
- `create_app()` sin argumentos (ruta de `uvicorn --factory`) deberá construir
  el verificador real a partir de `Settings` cuando `AUTH_MODE=identity_platform`;
  nunca a partir de una variable que elija un simulador.

### 2.1 Limitación conocida: `es_simulado` no es una garantía de seguridad

`es_simulado` es una **declaración** del propio objeto, no una prueba. C3 la
usa para impedir que un simulador declarado como tal se use fuera de las
pruebas, pero **`es_simulado = False` no demuestra que el verificador compruebe
firmas**: cualquier objeto que cumpla el contrato (`verificar` y `es_simulado`)
pasa la comprobación estructural de `create_app`. Hoy el riesgo está acotado
porque:

- ningún verificador con `es_simulado = False` existe en `app/`;
- la ruta de arranque real (`create_app()` sin argumentos, `uvicorn --factory`)
  no inyecta ninguno, por lo que `identity_platform` no arranca;
- la inyección solo es posible desde código, nunca desde el entorno.

A resolver en C4, **antes** de permitir el arranque en la nube:

- `create_app()` debe construir el verificador real ella misma (una clase
  concreta de `app/`), en lugar de aceptar cualquier objeto que cumpla el
  protocolo en entornos cloud; por ejemplo, exigir en la nube una instancia de
  esa clase concreta.
- Las pruebas de C4 deben demostrar el rechazo criptográfico (firma ajena,
  `alg` distinto, `aud`/`iss` de otro proyecto, `exp` vencido), no solo el
  valor de `es_simulado`.

## 3. Comprobaciones mínimas del verificador real

Según la documentación de Firebase/Identity Platform para verificar ID tokens
con bibliotecas de terceros **[POR VERIFICAR la versión vigente]**:

| Elemento | Condición |
|---|---|
| Firma | RS256, con la clave pública indicada por `kid`, obtenida de los certificados públicos de `securetoken@system.gserviceaccount.com`, con caché según `Cache-Control` |
| `alg` | Exactamente `RS256` (rechazar `none`, HS256, etc.) |
| `aud` | Igual a `GCP_PROJECT_ID` |
| `iss` | `https://securetoken.google.com/<GCP_PROJECT_ID>` |
| `exp` | Futuro (con un margen de reloj pequeño y explícito) |
| `iat` | Pasado |
| `auth_time` | Pasado |
| `sub` | No vacío, ≤ 128 caracteres; es el `uid` |
| Tenant | Solo si se usan tenants de Identity Platform (no previsto) **[POR VERIFICAR]** |

Nunca se acepta un token decodificado sin comprobar su firma.

## 4. Opciones de implementación (requieren autorización: dependencia nueva)

| Opción | Notas |
|---|---|
| `firebase-admin` (`auth.verify_id_token`) | Hace todas las comprobaciones; `check_revoked=True` añade una llamada de red por petición. Dependencia más pesada |
| `google-auth` (`google.oauth2.id_token.verify_firebase_token`) | Más ligera; verifica firma, `aud` y `exp`; `iss`, `auth_time` y `sub` deben comprobarse aparte **[POR VERIFICAR]** |

En ambos casos hay que confirmar la compatibilidad con Python 3.12 y las
versiones fijadas en `requirements.txt`.

## 5. Pruebas previstas para C4

- Tokens firmados en la propia prueba con una clave RSA local y un proveedor
  de claves inyectado (sin red): firma válida, firma ajena, `alg` distinto,
  `aud`/`iss` de otro proyecto, `exp` vencido, `iat`/`auth_time` futuros,
  `sub` vacío o largo.
- Fallo al obtener las claves → 503.
- Emulador de Authentication solo en local (`FIREBASE_AUTH_EMULATOR_HOST`,
  proyecto `demo-*`); C2 ya lo prohíbe en la nube. Los tokens del emulador no
  están firmados **[POR VERIFICAR]**: el verificador real nunca debe aceptarlos
  fuera del emulador.

## 6. Pendientes para C5 y C6 (no implementados)

- MFA TOTP: nombre y valor del claim de segundo factor
  (`firebase.sign_in_second_factor`) **[POR VERIFICAR]**; se expondrá en
  `IdentidadVerificada.segundo_factor`.
- Sesiones e inactividad de 15 minutos: el ID token dura una hora y no se
  puede acortar **[POR VERIFICAR]**; por eso se requiere una sesión en el
  servidor (migración nueva). `autenticado_en` (`auth_time`) servirá para
  exigir un inicio de sesión reciente al crearla.
- Documentación del esquema Bearer en OpenAPI (C8).
