# Fase 3 — Autenticación con Identity Platform

Documento técnico de la fase 3. Las decisiones aprobadas están en
`docs/01-alcance.md` (§8.9 a §8.17) y en `CLAUDE.md` §5. Lo marcado como
**[POR VERIFICAR]** no se ha comprobado contra la documentación oficial ni con
pruebas y no debe darse por cierto. Lo marcado **[VERIFICADO EN EL CÓDIGO]** se
comprobó leyendo el código de `firebase-admin` 7.8.0 instalado y con pruebas
locales.

> **No está listo para producción.** Faltan el frontend de inscripción y
> desafío TOTP (fase 5) y la verificación con Identity Platform real (§6.3 y
> §7.6).

## 1. Flujo de una petición (`AUTH_MODE=identity_platform`)

Desde C6 el flujo tiene dos fases (detalle en §7):

**Creación de la sesión: `POST /sesiones`**, la única ruta que acepta Bearer.

```
Authorization: Bearer <ID token>
  → extraer_token_bearer        (app/core/seguridad.py)          un único encabezado, gramática b64token, ≤ 8 KB
  → verificar_token             (app/core/seguridad.py)          delega en el verificador seleccionado por create_app
      └ VerificadorIdentityPlatform.verificar  (app/core/identity_platform.py)
          ├ sin FIREBASE_AUTH_EMULATOR_HOST (en cada petición)
          ├ firebase_admin.auth.verify_id_token(check_revoked=True, clock_skew_seconds=5)
          └ auth_time presente y no futuro; sin tenant
  → exigir_mfa_totp             (app/core/seguridad.py)          sign_in_second_factor == "totp" (C5), si no 403
  → crear_sesion                (app/services/sesiones.py)       auth_time ≤ 5 min; usuario activo con rol; inserta la sesión
  → cookies __Host- de sesión y CSRF + csrf_token en el cuerpo
```

**Resto de endpoints protegidos:** solo la cookie de sesión.

```
Cookie __Host-stockalert-sesion (+ X-CSRF-Token en POST/PUT/PATCH/DELETE)
  → validar_sesion              (app/services/sesiones.py)       UPDATE condicional: no revocada, inactividad ≤ 15 min,
                                                                 duración máxima; CSRF; usuario activo + rol + sede
  → Actor                       (mismas reglas PN-02, C1 y D1–D5 que en modo dev)
```

- `X-Usuario-Uid` solo interviene en `AUTH_MODE=dev`.
- Resultados: token rechazado → 401 `invalid_token`; fallo del proveedor de
  certificados, emulador detectado tras el arranque u otro fallo interno → 503
  `AUTENTICACION_NO_DISPONIBLE`. Ningún token ni mensaje del SDK llega a la
  respuesta ni a los registros (las excepciones se descartan con `from None`).

## 2. Selección del verificador (`create_app`)

| Situación | Resultado |
|---|---|
| `AUTH_MODE=dev` | Sin verificador; uno inyectado se rechaza |
| `identity_platform` sin inyección | Se construye `VerificadorIdentityPlatform(GCP_PROJECT_ID)` con ADC. Si falla (sin ADC, sin proyecto, emulador configurado) la API **no arranca** |
| Inyección de una instancia de `VerificadorIdentityPlatform` (clase exacta) | Se acepta en cualquier entorno si su proyecto coincide con `GCP_PROJECT_ID` y no hay emulador configurado |
| Subclase de `VerificadorIdentityPlatform` | Rechazada |
| Objeto arbitrario (aunque declare `es_simulado = False`) | Rechazado en todos los entornos |
| Simulador (`es_simulado = True`, solo en `tests/`) | Solo con `ENVIRONMENT=test` y sin variables de Cloud Run |

Con esto queda resuelta la limitación registrada en C3: `es_simulado = False`
ya no basta para que un objeto se acepte como verificador.

## 3. Verificador real (`VerificadorIdentityPlatform`)

### 3.1 Inicialización

- `firebase_admin.initialize_app(credentials.ApplicationDefault(),
  options={"projectId": GCP_PROJECT_ID, "httpTimeout": 10}, name=<único>)`:
  app con nombre propio (no usa la app por defecto del SDK).
- Las ADC se resuelven al construir (`get_credential()`) para fallar cerrado.
  En Cloud Run provienen de la cuenta de servicio del servicio; en local, de
  `gcloud auth application-default login`. **No se usan archivos de clave.**
- Nota: la verificación de tokens no usa las credenciales (solo descarga
  certificados públicos); exigirlas al arrancar es una decisión de fallo
  cerrado y anticipa su uso en el servicio de administración de identidades.
  Sin credenciales locales, `google.auth.default()` puede intentar el servidor
  de metadatos de GCE antes de fallar **[POR VERIFICAR: tiempo de espera]**.

### 3.2 Comprobaciones

| Elemento | Quién lo comprueba |
|---|---|
| `kid` presente, `alg` = RS256 (rechaza `none`, HS256, RS512…) | SDK **[VERIFICADO EN EL CÓDIGO]** |
| Firma con los certificados de `securetoken@system.gserviceaccount.com` (caché según Cache-Control) | SDK (`google.oauth2.id_token.verify_token`) **[VERIFICADO EN EL CÓDIGO]** |
| `aud` = proyecto; `iss` = `https://securetoken.google.com/<proyecto>`; no es un custom token | SDK **[VERIFICADO EN EL CÓDIGO]** |
| `sub` cadena no vacía ≤ 128 | SDK; además `IdentidadVerificada` rechaza espacios en los extremos |
| `iat` no futuro, `exp` no vencido (tolerancia 5 s) | SDK (`google.auth.jwt`) **[VERIFICADO EN EL CÓDIGO]** |
| `auth_time` presente, numérico y no futuro | **Verificador propio** (el SDK no lo comprueba) |
| Sin `firebase.tenant` | **Verificador propio** (el proyecto no usa tenants) |
| Sin emulador | **Verificador propio**, al construir y antes de cada verificación |

### 3.3 Emulador de Authentication

Con `FIREBASE_AUTH_EMULATOR_HOST` definido, `verify_id_token` **acepta el
contenido del token sin verificar la firma** **[VERIFICADO EN EL CÓDIGO y con
una prueba]**. Por eso el verificador real lo rechaza en cualquier entorno
(también definido pero vacío), al construir y en cada petición. El SDK vuelve a
leer la variable en cada llamada; entre la comprobación propia y la del SDK
queda una ventana mínima que solo explotaría quien ya pudiera modificar el
entorno del proceso.

### 3.4 Revocación (C6)

`check_revoked=True`. Como el ID token solo se usa para crear sesiones, la
consulta a Identity Platform ocurre una vez por inicio de sesión. El SDK
**[VERIFICADO EN EL CÓDIGO]** llama a `auth.Client.get_user(uid)` y rechaza
tokens emitidos antes de `tokens_valid_after_timestamp` (revokeRefreshTokens) y
cuentas deshabilitadas; una cuenta inexistente también se rechaza (401). Si
Identity Platform no responde, 503. Después, la revocación la gobiernan las
sesiones de servidor (§7) y `usuario.activo`.

**[POR VERIFICAR]** El permiso IAM que necesita la cuenta de servicio de Cloud
Run para `get_user` (lectura de usuarios de Identity Platform).

## 4. Dependencias

- `firebase-admin==7.8.0` (requirements.txt). Exige `httpx[http2]==0.28.1`, por
  lo que `requirements-dev.txt` pasó de `httpx==0.29.0` a `0.28.1` (dentro del
  rango que declara Starlette, `>=0.27,<0.29`). Aprobado por el equipo.
- Arrastra, entre otros, `google-auth`, `google-api-core[grpc]`,
  `google-cloud-firestore`, `google-cloud-storage`, `PyJWT[crypto]` y
  `cryptography`. Aumentan el tamaño de la imagen; Firestore y Storage no se
  usan.

## 5. Pruebas (sin red ni GCP)

`tests/test_verificador_identity_platform.py`:

- Claves RSA y certificado X.509 generados en la prueba; tokens firmados con
  PyJWT; verificación con el SDK oficial completo.
- Solo se sustituye la descarga HTTP de certificados
  (`firebase_admin._token_gen.CertificateFetchRequest.__call__`, interfaz
  privada del SDK: revisar al actualizar `firebase-admin`) y
  `google.auth.default` (ADC simuladas).
- Cubre: token válido, firma ajena, `kid` desconocido o ausente, `alg` none,
  HS256 con el certificado como secreto, RS512, contenido alterado, tokens
  malformados, `exp` vencido, `aud`/`iss` de otro proyecto, `sub` inválido,
  `iat`/`auth_time` futuros, tenant, custom token, fallo de certificados (503),
  emulador al construir y tras el arranque, ausencia de ADC o proyecto, y la
  selección del verificador en `create_app`.

## 6. MFA TOTP obligatorio (C5)

### 6.1 Política implementada

- Aplica a **todos** los empleados en `AUTH_MODE=identity_platform`
  (administradores y operadores de las tres sedes), sin excepciones por rol.
- Orden en `obtener_actor` (`app/api/deps.py`):
  1. Bearer → verificación criptográfica (C3/C4). Token ausente o inválido → **401**.
  2. `exigir_mfa_totp` (`app/core/seguridad.py`). Sin evidencia de TOTP →
     **403 `MFA_REQUERIDO`**. No se resuelve el usuario en PostgreSQL (desde C7
     solo se inserta el evento de auditoría): el resultado no revela si el
     `uid` existe, ni se llega a ninguna operación de negocio.
  3. Usuario activo con rol y sede en PostgreSQL (sin cambios) → 401 si no.
  4. Autorización del endpoint (PN-02, C1, D1–D5, sin cambios).
- Única evidencia admitida: `firebase.sign_in_second_factor` del ID token
  verificado, con valor **exactamente** `"totp"` (identificador del factor TOTP
  en el SDK de Firebase). Sin normalización: ausente, `null`, vacío, `"phone"`,
  `"TOTP"`, con espacios, no textual o fuera del claim `firebase` → 403.
- Ningún encabezado, parámetro ni cuerpo enviado por el cliente interviene.
- Endpoints públicos sin cambios: `/salud`, `/docs`, `/openapi.json`.
- `AUTH_MODE=dev` no aplica MFA (solo local y pruebas, C2).
- FastAPI **no** genera ni verifica códigos TOTP ni guarda secretos TOTP: eso lo
  hace Identity Platform.

### 6.2 Proceso previsto de incorporación de empleados (no implementado)

| Paso | Quién / dónde | Estado |
|---|---|---|
| 1. Crear la cuenta (correo y contraseña) en Identity Platform, sin registro público | Servicio privado de administración de identidades (C9) | Pendiente |
| 2. Registrar `usuario` (uid) y su `asignacion_rol` (rol y sede) en PostgreSQL | Mismo servicio (C9), con autorización de administrador | Pendiente |
| 3. Verificar el correo del empleado (la inscripción de TOTP lo exige) | Enlace de verificación de Identity Platform | Pendiente |
| 4. Primer acceso: inicio de sesión con contraseña e **inscripción de TOTP** (código QR en la app autenticadora) | Frontend con Firebase JavaScript SDK (`TotpMultiFactorGenerator`) | Pendiente (fase 5) |
| 5. Nuevo inicio de sesión resolviendo el desafío TOTP → ID token con `sign_in_second_factor = "totp"` | Frontend con Firebase JavaScript SDK | Pendiente (fase 5) |
| 6. Acceso a la API | Backend (este cambio) | **Implementado** |

Durante los pasos 1 a 5 el empleado puede tener un ID token válido de un solo
factor, pero la API le responde 403 `MFA_REQUERIDO` en todos los endpoints
protegidos: **no puede operar sobre inventarios antes de completar MFA**. El
frontend deberá usar ese código para conducirlo a la inscripción o al desafío.

### 6.3 Pendientes de verificación con Identity Platform real

No se ha probado contra Identity Platform; deben confirmarse en una prueba de
integración real antes de producción:

- **[POR VERIFICAR] Renovación de ID tokens:** que el token renovado con el
  refresh token (cada hora) conserve `sign_in_second_factor = "totp"`. Si no lo
  conservara, el empleado recibiría 403 tras la renovación y tendría que volver
  a iniciar sesión con TOTP (fallo seguro, pero con impacto de uso).
- **[POR VERIFICAR] Token inmediatamente posterior a la inscripción:** si el
  token de la sesión en la que se inscribe TOTP refleja ya el segundo factor o
  si se requiere un nuevo inicio de sesión (con la política actual, sin el
  claim el acceso se deniega).
- **[POR VERIFICAR] Habilitación de TOTP** en el proyecto de Identity Platform
  (configuración del proyecto) y formato exacto del claim en tokens reales.
- **[POR VERIFICAR] Requisito de correo verificado** en el flujo concreto del
  frontend para cuentas creadas por el administrador.

### 6.4 Riesgos conocidos

- **Recuperación de MFA:** un empleado que pierde su autenticador no puede
  acceder. La baja del factor y su reinscripción deberán hacerse desde el
  servicio de administración de identidades (C9), con autorización de
  administrador y auditoría; el procedimiento no está diseñado
  **[PENDIENTE]**. No existe código de recuperación propio.
- **Administrador sin MFA:** también queda bloqueado; debe existir un
  procedimiento de emergencia fuera de la aplicación (consola de GCP con IAM)
  **[PENDIENTE de definir]**.
- **Revocación:** resuelta en C6 (§3.4 y §7).
- **Fuerza del segundo factor:** la API confía en que Identity Platform solo
  emite `"totp"` tras resolver el desafío; no se valida nada más del TOTP en el
  backend (es el diseño previsto).

## 7. Sesiones de servidor (C6)

### 7.1 Modelo (migración `0002`, tabla `sesion`)

- Una fila por inicio de sesión y dispositivo, ligada a `usuario_id` y al `uid`
  del ID token que la creó (se comprueba en cada petición).
- `hash_identificador` y `hash_csrf`: SHA-256 de secretos aleatorios de 256 bits
  (`secrets.token_urlsafe(32)`). El valor de la cookie y el token CSRF **nunca**
  se guardan. Al ser secretos de alta entropía, SHA-256 sin sal es suficiente.
- `segundo_factor` con restricción `= 'totp'`: la base de datos no admite una
  sesión sin MFA TOTP.
- `autenticado_en` (`auth_time`), `creada_en`, `ultima_actividad_en`,
  `expira_en`, `revocada_en` + `motivo_revocacion` (`CIERRE`,
  `REVOCACION_INDIVIDUAL`, `REVOCACION_TOTAL`, `REEMPLAZADA`) y `dispositivo`
  (User-Agent, solo descriptivo).

### 7.2 Reglas

| Regla | Valor | Estado |
|---|---|---|
| Inactividad máxima | 15 minutos, reloj de PostgreSQL | APROBADO |
| Autenticación reciente para crear la sesión | `auth_time` ≤ 5 minutos; si no, 401 `AUTENTICACION_RECIENTE_REQUERIDA` | Implementado |
| Duración máxima absoluta | 12 horas | **[PROVISIONAL]**, constante `DURACION_MAXIMA` |
| Renovación | Solo la actividad de una sesión vigente; nunca se reactiva una vencida | Implementado |

- Validación en un **único UPDATE condicional** (no revocada, inactividad y
  duración vigentes) que registra la actividad. Una revocación concurrente ya
  confirmada prevalece (READ COMMITTED reevalúa la condición tras la espera;
  probado).
- Todo fallo de sesión responde 401 `SESION_INVALIDA`, sin distinguir causa.
- Un nuevo inicio de sesión en el mismo navegador revoca la sesión anterior
  (`REEMPLAZADA`).

### 7.3 Cookies y CSRF

- `__Host-stockalert-sesion`: `Secure`, `HttpOnly`, `SameSite=Strict`,
  `Path=/`, sin `Domain`, `Max-Age` = duración máxima.
- `__Host-stockalert-csrf`: igual pero legible por JavaScript (patrón *double
  submit* validado contra el hash del servidor). Los métodos no seguros exigen
  `X-CSRF-Token`, comparado en tiempo constante; si falta o no corresponde, 403
  `CSRF_INVALIDO` y la operación no se ejecuta. `POST /sesiones` no lo exige:
  requiere un Bearer, que un sitio ajeno no puede enviar.
- Respuestas de sesión con `Cache-Control: no-store`.

### 7.4 Endpoints (solo `AUTH_MODE=identity_platform`)

| Método | Ruta | Autenticación | Efecto |
|---|---|---|---|
| POST | `/sesiones` | Bearer (ID token reciente con TOTP) | Crea la sesión y las cookies |
| GET | `/sesiones` | Cookie | Sesiones vigentes propias (`actual` marca la de la petición) |
| DELETE | `/sesiones/actual` | Cookie + CSRF | Cierra la sesión actual y borra las cookies |
| DELETE | `/sesiones/{id}` | Cookie + CSRF | Revoca una sesión propia (404 si no es propia o ya no está activa) |
| DELETE | `/sesiones` | Cookie + CSRF | Revoca todas las sesiones propias |

Un Bearer **no** autentica los endpoints de negocio: eludiría la inactividad de
15 minutos. La revocación de sesiones de **otros** usuarios queda para el
servicio de administración de identidades (C9).

### 7.5 Pruebas

`tests/test_sesiones.py`: atributos de cookies, secretos solo como hash,
autenticación reciente, inactividad y duración máxima sin renovación,
dispositivos independientes, revocación individual, total y de la sesión
actual, reutilización, reemplazo, CSRF, revocación concurrente y uso
concurrente. La revocación en Identity Platform, en
`tests/test_verificador_identity_platform.py`.

### 7.6 Riesgos y pendientes

- **Alojamiento del frontend [POR VERIFICAR]:** las cookies `__Host-` con
  `SameSite=Strict` exigen que el frontend y la API compartan sitio (mismo
  dominio registrable) y HTTPS. Si se usa Firebase Hosting con reescritura a
  Cloud Run, solo se reenvía la cookie `__session`; habría que adaptar el nombre
  y revisar el diseño.
- Duración máxima de 12 horas provisional: requiere confirmación del equipo.
- Limpieza periódica de sesiones antiguas (retención de la tabla `sesion`) no
  implementada; PN-11 no cubre esta tabla y sigue pendiente.
- Sin límite de sesiones simultáneas por usuario.
- Cada petición autenticada escribe en `sesion` (registro de actividad).
- Documentación de cookies, Bearer y errores en OpenAPI: hecha en C8 (§9).

## 8. Auditoría de seguridad (C7)

Reutiliza `operacion_auditoria` y `auditar()` (`app/services/registro.py`); la
tabla ya es inmutable (trigger que impide UPDATE y DELETE).

| Evento (`operacion`) | Resultado | Cuándo | Transacción |
|---|---|---|---|
| `SESION_CREADA` | EXITO | `POST /sesiones` (detalle: factor y si reemplaza otra sesión) | La misma de la sesión |
| `SESION_CERRADA` / `SESION_REVOCADA` | EXITO | Cierre de la sesión actual / revocación individual | La misma |
| `SESIONES_REVOCADAS` | EXITO | Revocación total (detalle: número revocado) | La misma |
| `INICIO_SESION_RECHAZADO` | RECHAZO | Identidad **verificada** rechazada: `MFA_REQUERIDO`, `AUTENTICACION_RECIENTE_REQUERIDA`, `USUARIO_NO_HABILITADO` (detalle: motivo y uid) | Propia |
| `CSRF_RECHAZADO` | RECHAZO | Sesión válida con CSRF ausente o erróneo (detalle: método y ruta) | Propia |
| `AUTORIZACION_DENEGADA` | RECHAZO | Escritura denegada a un usuario autenticado (403 `PERMISO_DENEGADO`; detalle: método, ruta, código) | Propia |

Las operaciones administrativas y de inventario ya se auditaban (fase 1–2) y no
cambian.

- **Sin secretos:** `auditar` rechaza (`DetalleSensible`) cualquier clave de
  `detalle` que contenga `token`, `cookie`, `csrf`, `secret`, `password`,
  `contrase`, `authorization` o `totp_secret`, también anidada. Los tokens
  Bearer, el valor de las cookies, el token CSRF y los secretos TOTP (que el
  backend nunca recibe) no se registran.
- **Tokens no verificados** (Bearer ausente, mal formado o rechazado): solo un
  aviso en el log, sin token; no se escribe en PostgreSQL para no amplificar
  peticiones anónimas. Fallo del verificador: error en el log.
- **Fallos:** los eventos de éxito comparten transacción con la operación (sin
  auditoría no hay sesión ni revocación). Los rechazos usan una transacción
  propia; si la auditoría falla se registra un error en el log y se mantiene el
  rechazo original.
- **Consultas:** PN-11 (APROBADO 2026-12-10) establece únicamente que las
  consultas ordinarias de inventario no se auditan individualmente.
- **Lecturas denegadas:** hoy no se auditan; es una cuestión independiente de
  PN-11, **todavía no decidida**.
- **Acceso:** no hay endpoint de consulta de la auditoría (no amplía la
  superficie pública).

Riesgos pendientes: el trigger no impide `TRUNCATE` ni a un rol con privilegios
de propietario; la integridad completa exige que la API use un rol de base de
datos sin `TRUNCATE`, `UPDATE`, `DELETE` ni DDL sobre la tabla (configuración de
Cloud SQL e IAM, pendiente). Retención de la auditoría: se conserva durante todo
el MVP, sin eliminaciones automáticas (PN-11, APROBADO 2026-12-10;
`docs/01-alcance.md` §8.21).

## 9. Superficie pública y OpenAPI (C8)

### 9.1 Inventario de rutas

| Ruta | Acceso |
|---|---|
| `GET /salud` | Pública |
| `GET /docs`, `GET /openapi.json` | Públicas (documentación) |
| `POST /sesiones` | Pública, exige Bearer (ID token con TOTP); solo `identity_platform` |
| `/administracion/empleados…` (C9) | Protegidas (sesión, CSRF y administrador global); intermediario hacia el servicio privado |
| Todas las demás (sedes, inventario, catálogo, lotes, disponibilidad, reservas, sesiones) | Protegidas por `obtener_actor`: cookie de sesión + CSRF en escrituras (`identity_platform`) o `X-Usuario-Uid` (`dev`) |

Se desactivaron `/redoc` y `/docs/oauth2-redirect` (no se usan). Las pruebas
(`tests/test_superficie_publica.py`) recorren **todas** las operaciones del
documento OpenAPI y comprueban que, salvo las públicas, responden 401 sin
credenciales, con Bearer, con `X-Usuario-Uid` o con una sesión inexistente, y
403 `CSRF_INVALIDO` en escrituras sin CSRF. Una ruta nueva sin `obtener_actor`
hace fallar esas pruebas. También se prueba una matriz de roles con sesión.

### 9.2 OpenAPI

- `identity_platform`: esquemas `BearerIdToken` (solo `POST /sesiones`),
  `CookieSesion` y `CsrfToken` (escrituras). `X-Usuario-Uid` se retira del
  documento. `dev`: esquema `UidDesarrollo`.
- Toda operación protegida documenta 401 y 403 con `ErrorLeer`;
  `POST /sesiones` documenta además 503 `AUTENTICACION_NO_DISPONIBLE`.
- El documento no contiene la URL de la base de datos, el proyecto de GCP, uids
  de usuarios ni variables de credenciales (probado).

**[PENDIENTE]** Si `/docs` y `/openapi.json` deben seguir públicos en
producción: hoy se conservan por ser rutas ya aprobadas.

## 10. Administración privada de identidades (C9)

### 10.1 Arquitectura

```
Navegador ──cookie de sesión + X-CSRF-Token──▶ Servicio PÚBLICO (Cloud Run, app.main)
                                                 │ 1. sesión C6 + CSRF + administrador global
                                                 │ 2. ID token de Google (metadatos, audiencia = servicio privado)
                                                 ▼   X-Serverless-Authorization: Bearer <ID token de Google>
                                                     X-StockAlert-Sesion: <sesión>, X-CSRF-Token
                                    Servicio PRIVADO (Cloud Run con IAM, app.admin.main)
                                                 │ 0. Cloud Run: el invocador tiene roles/run.invoker (IAM)
                                                 │ 3. revalida sesión, CSRF y administrador global ACTIVO
                                                 ▼ 4. Identity Platform (firebase-admin) y PostgreSQL
```

- El navegador nunca habla con el servicio privado y nunca envía credenciales
  privilegiadas: solo su sesión. El público no importa `app.admin` ni llama a
  funciones de gestión de cuentas (probado).
- El privado **no confía** en la identidad que declare el público: sin una
  sesión C6 vigente de un administrador activo responde 401/403 aunque Cloud
  Run haya admitido la invocación. Ignora cookies, `Authorization`,
  `X-Usuario-Uid` y cualquier otra cabecera.
- Cliente real (`ClienteAdministracionCloudRun`): ID token del servidor de
  metadatos con la audiencia configurada, `X-Serverless-Authorization`, sin
  redirecciones, rutas en lista blanca, tiempo de espera de 15 s; fallos y
  respuestas no JSON de Cloud Run → 503 `ADMINISTRACION_NO_DISPONIBLE`.
- **[POR VERIFICAR]** que Cloud Run valide `X-Serverless-Authorization` como se
  documenta (y qué cabeceras entrega al contenedor) en un despliegue real.
- Sin OpenAPI ni `/docs` en el servicio privado.

### 10.2 Operaciones (privado: `/empleados`; público: `/administracion/empleados`)

| Operación | Orden | Fallo parcial |
|---|---|---|
| Alta (`POST`) | Validación en BD → `auth.create_user` (sin contraseña, correo sin verificar) → alta en BD | Si falla la BD, `auth.delete_user` (compensación); si también falla: 503 `IDENTIDAD_NO_SINCRONIZADA` y auditoría `EMPLEADO_CREACION_INCONSISTENTE`. La cuenta sin fila en BD no obtiene sesión |
| Rol y sede (`PUT …/rol`) | Solo BD; revoca las sesiones del empleado | — |
| Desactivación | BD (inactivo + sesiones revocadas) → `update_user(disabled=True)` + `revoke_refresh_tokens` | 503 `IDENTIDAD_NO_SINCRONIZADA`, acceso ya bloqueado; reintento idempotente |
| Activación | `update_user(disabled=False)` → BD | Si falla la BD, sigue sin acceso |
| Recuperación de TOTP | BD (constancia + sesiones revocadas) → `revoke_refresh_tokens` → contraseña aleatoria desconocida → retirada de factores | 503 y auditoría `IDENTIDAD_SINCRONIZACION_PENDIENTE`; la cuenta sigue con su TOTP |

Reglas: solo administrador global; nunca menos de un administrador activo
(`ULTIMO_ADMINISTRADOR`, serializado con un bloqueo de aviso y probado con
concurrencia); nadie se desactiva ni recupera su propio TOTP
(`OPERACION_SOBRE_SI_MISMO`). PostgreSQL no guarda correos ni datos de MFA.
Migración `0003`: motivo de revocación `ADMINISTRATIVA`.

### 10.3 Firebase Admin SDK (comprobado en firebase-admin 7.8.0)

- Existen y se usan: `auth.create_user`, `auth.update_user` (`disabled`,
  `password`), `auth.delete_user`, `auth.revoke_refresh_tokens`.
- **No existe** gestión de MFA en el SDK de Python (`update_user` no acepta
  factores). La retirada usa la API REST de administración de Identity
  Toolkit `POST /v1/projects/{proyecto}/accounts:update` con `localId` y
  `mfa.enrollments = []`, autenticada con el token OAuth de la cuenta de
  servicio (ADC; permiso `firebaseauth.users.update`). No se usa
  `mfaEnrollment:withdraw`, que exige el ID token del propio usuario.
- `enrollments = []` **elimina TODOS los factores inscritos** de la cuenta (no
  solo el TOTP perdido); el campo `mfa` no modifica correo, nombre ni estado.
  **[POR VERIFICAR]** con Identity Platform real.

### 10.4 Recuperación controlada de TOTP (sin bypass de MFA)

1. El empleado solicita la recuperación a **otro** administrador.
2. Ese administrador verifica su identidad fuera de banda (presencial o
   videollamada con documento) y registra el método y una referencia sin datos
   personales (`RECUPERACION_TOTP_INICIADA`).
3. El sistema revoca sesiones y tokens, sustituye la contraseña por un valor
   aleatorio que nadie conoce y retira los factores (`…_COMPLETADA`).
4. El backend **no** envía ni genera enlaces de restablecimiento. El propio
   empleado solicita el restablecimiento seguro de contraseña al correo
   verificado de su cuenta (flujo de Identity Platform desde el frontend,
   fase 5), inicia sesión con la contraseña nueva e **inscribe un TOTP nuevo**.
   Hasta completar ambos pasos la API le responde 403 `MFA_REQUERIDO`: nunca hay
   acceso sin TOTP.

### 10.5 Recuperación del último administrador (procedimiento manual)

No existe ninguna vía automática ni anónima. Si no queda ningún administrador
operativo (por ejemplo, el único perdió su TOTP):

1. Lo autoriza por escrito la dirección de la cadena; actúan **dos personas**
   (principio de cuatro ojos): una con rol de propietario del proyecto de GCP y
   otra que verifica la identidad del administrador.
2. Desde la consola de GCP / Identity Platform (no desde la aplicación), con
   una cuenta humana con MFA, se retira el segundo factor o se crea una cuenta
   nueva para el administrador, cuya identidad se verifica presencialmente.
3. Si hace falta, un operador de base de datos con acceso de emergencia
   (rol distinto del de la aplicación, acceso temporal registrado) crea o
   reactiva la fila de `usuario` y `asignacion_rol` del administrador.
4. Se revocan las sesiones del administrador afectado y se deja constancia en
   un acta; los registros de Cloud Audit Logs de GCP documentan la intervención.
5. El administrador inscribe un TOTP nuevo y crea al menos un **segundo
   administrador** para evitar repetir el procedimiento.

### 10.6 Riesgos

- La API REST de MFA y la validación de `X-Serverless-Authorization` están sin
  verificar en GCP real.
- El alta deja la cuenta habilitada sin contraseña: el empleado la establece
  con el restablecimiento por correo; el primer acceso y la inscripción de
  TOTP dependen del frontend (fase 5).
- Conciliación manual de cuentas huérfanas en Identity Platform
  (`EMPLEADO_CREACION_INCONSISTENTE`); no hay tarea automática.
- El ID token de Google se solicita en cada llamada (sin caché).

## 11. IAM y despliegue (C10)

Matriz IAM, roles de base de datos, secretos, auditoría, costes y pasos de
despliegue: `docs/fase3-iam-despliegue.md`.
