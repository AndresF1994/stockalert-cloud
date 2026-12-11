# Fase 5 — Frontend (F5-1: base · F5-2: autenticación · F5-3: inventarios)

Estado: **F5-1** (PR #7) y **F5-2** (PR #8) integrados. **F5-3 implementado**, pendiente de revisión. Tecnología confirmada: HTML5,
CSS3 y JavaScript con ES Modules, sin frameworks de frontend ni dependencias nuevas.

## 1. Arquitectura

- El frontend lo sirve el **servicio público** (`app.main`) en **`/app/`**, desde
  `app/static/`: un solo origen, así que no hace falta CORS y las cookies
  `__Host-` (`Secure`, `HttpOnly`, `SameSite=Strict`) funcionan directamente.
- Es una aplicación de una sola página con **navegación por hash** (`#/inicio`).
  El servidor no genera HTML.
- El servicio privado de administración (`app/admin/`) y el consumidor de
  eventos (`app/worker/`) **no** sirven el frontend.
- La raíz `/` no cambia (sigue respondiendo 404).

```
app/static/
  index.html              documento único, sin scripts ni estilos en línea
  css/base.css            variables, tipografía, diseño adaptable y tema oscuro
  css/componentes.css     tarjetas, avisos, botones y navegación
  img/icono.svg
  js/main.js              arranque: GET /yo, enrutado y navegación
  js/api.js               fetch del mismo origen, CSRF, ErrorLeer, evento de sesión inválida
  js/dom.js               construcción segura del DOM (texto y atributos permitidos)
  js/estado.js            identidad en memoria (nada persistente)
  js/enrutador.js         navegación por hash
  js/vistas/              inicio, sin-sesion, mensajes (error y ruta inexistente)
```

## 2. `GET /yo`

- Ruta protegida con `ActorDep`.
- Devuelve **únicamente** `usuario_id`, `uid`, `rol` (`ADMINISTRADOR` u
  `OPERADOR`) y `sede_id` (null para el administrador global).
- Responde 401 sin sesión, con la sesión revocada o con credenciales que no son
  de sesión.
- El frontend lo usa solo para mostrar u ocultar opciones; **el backend sigue
  autorizando cada operación**.

## 3. Seguridad

| Medida | Detalle |
|---|---|
| CSP de la aplicación (todas las respuestas salvo `/docs`) | Ver la lista detallada debajo de la tabla |
| CSP de `/docs` | Swagger UI desde `cdn.jsdelivr.net`. Su script en línea se autoriza **por hash SHA-256** calculado sobre el HTML de cada respuesta, nunca con `'unsafe-inline'` en scripts. Los estilos en línea sí se permiten, porque Swagger UI los necesita |
| Otras cabeceras | `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, COOP y CORP `same-origin`, `Permissions-Policy` restrictiva y HSTS |
| Caché | API y errores: `no-store`. Estáticos: `no-cache` con revalidación por ETag |
| XSS | Solo `textContent` y una lista cerrada de atributos (`dom.js`). Enlaces solo del mismo origen. Prohibidos `innerHTML`, `eval` y manejadores en línea. Una prueba revisa el código fuente |
| CSRF | `api.js` copia la cookie `__Host-stockalert-csrf` en `X-CSRF-Token` en POST, PUT, PATCH y DELETE. Las peticiones usan `mode` y `credentials` `same-origin` |
| Credenciales | La cookie de sesión es HttpOnly y JavaScript nunca la lee. Sin `localStorage` ni `sessionStorage`. Ningún secreto ni configuración de Firebase en los estáticos |
| Rutas de los estáticos | Solo lectura (405 en otros métodos). No permiten salir del directorio |
| Superficie | Fuera del OpenAPI solo existen `/docs`, `/openapi.json` y el montaje `/app` (lo comprueba una prueba) |

**CSP de la aplicación**, directiva a directiva:
- `default-src 'none'`;
- `'self'` para scripts, estilos, imágenes, fuentes, `connect-src`, el manifiesto y `form-action`;
- `base-uri 'none'`, `frame-ancestors 'none'` y `object-src 'none'`;
- Trusted Types obligatorios (`require-trusted-types-for 'script'` y `trusted-types 'none'`).

## 4. Criterios de aceptación de F5-1 (cubiertos por `tests/test_frontend_base.py`)

1. `/app/` sirve el HTML, el CSS, los módulos JavaScript y el SVG con su tipo MIME y las cabeceras de seguridad. `/app` redirige a `/app/`.
2. Las rutas de la API no cambian. Las rutas de error también llevan las cabeceras.
3. `GET /yo` cumple el contrato de cuatro campos y se comporta igual en el modo `dev` (con `X-Usuario-Uid`).
4. `/docs` funciona con una CSP por hash.
5. La revisión estática del HTML y del JavaScript pasa, y los estáticos no contienen secretos.
6. El servicio privado no expone ni el frontend ni `/yo`.

## 5. F5-2: autenticación (Identity Platform + TOTP)

Decisiones técnicas autorizadas para F5-2 (2026-12-10):
- SDK web de Firebase modular con versión exacta y verificada;
- la CSP solo se amplía con los orígenes necesarios;
- configuración pública en `GET /configuracion-frontend`;
- `inMemoryPersistence`;
- FastAPI sigue siendo la autoridad de sesiones, roles, permisos y sedes.

### 5.1 SDK de Firebase

| Aspecto | Detalle |
|---|---|
| Versión | **13.5.0**: los módulos oficiales para navegador `firebase-app.js` y `firebase-auth.js` de `www.gstatic.com/firebasejs/13.5.0/` |
| Verificación | Son idénticos byte a byte a los del paquete npm `firebase@13.5.0`, cuya integridad sha512 del registro se comprobó. Las pruebas fijan el SHA-256 de cada archivo (`tests/test_frontend_autenticacion.py`) |
| Distribución | Copiados **sin modificar** en `app/static/vendor/firebase/13.5.0/`. `.gitattributes` evita conversiones de fin de línea. Licencia Apache-2.0 (cabeceras incluidas) |
| Import map | `firebase-auth.js` importa `firebase-app.js` por su URL de gstatic. Un import map en línea la redirige al archivo local, sin cargar nada de la CDN. Es el **único** script en línea y la CSP lo autoriza por hash |
| Inicialización | `initializeAuth(app, { persistence: inMemoryPersistence })` sin `popupRedirectResolver`: sin ventanas emergentes, redirecciones, iframes ni reCAPTCHA. El SDK se carga de forma diferida, solo en la vista de acceso |

### 5.2 CSP

Respecto de F5-1, la CSP cambia solo en dos directivas:
- `script-src 'self' 'sha256-<import map>'`;
- `connect-src 'self' https://identitytoolkit.googleapis.com https://securetoken.googleapis.com`.

Siguen igual:
- sin `unsafe-inline` ni `unsafe-eval`;
- Trusted Types obligatorios sin políticas (`trusted-types 'none'`);
- `frame-src` sigue cerrado (`default-src 'none'`).

### 5.3 `GET /configuracion-frontend` (ruta pública habilitada para F5-2)

- Solo existe con `AUTH_MODE=identity_platform`.
- Devuelve exactamente `api_key`, `auth_domain` y `project_id`.
- La clave de API web **no es un secreto**: identifica el proyecto y debe restringirse por dominio en GCP.
- Variables de entorno:
  - `FIREBASE_WEB_API_KEY`, validada con el formato de las claves de Google;
  - `FIREBASE_AUTH_DOMAIN`, opcional; por defecto `<GCP_PROJECT_ID>.firebaseapp.com`.
- Sin clave configurada responde 503 `CONFIGURACION_FRONTEND_NO_DISPONIBLE`.

### 5.4 Flujo (`js/flujo-autenticacion.js`, con dependencias inyectadas)

1. **Correo y contraseña** con Firebase. La contraseña se borra del campo al enviarla y nunca se guarda.
2. Según la cuenta:
   - **con TOTP inscrito**, desafío TOTP (`resolveSignIn`);
   - **sin segundo factor**, **inscripción inicial**: clave y URI `otpauth` como texto para la entrada manual, sin generar QR, y confirmación con un código. Después hay que **volver a iniciar sesión**, porque el token de la inscripción no acredita el segundo factor.
3. Solo después del desafío TOTP se llama a `POST /sesiones` con el ID token. **La API de negocio no se usa antes del TOTP**: el backend exige además `sign_in_second_factor = totp` (403 `MFA_REQUERIDO`).
4. Tras crear la sesión, o ante cualquier fallo, `signOut` de Firebase limpia su estado en memoria. La sesión de FastAPI (cookie `__Host-`) no se toca.
5. **Cierre de sesión:** `DELETE /sesiones/actual` con `X-CSRF-Token`.
6. **Sesión vencida o revocada:** cualquier 401 devuelve a la pantalla de acceso con un aviso.
7. **Errores con mensajes seguros:** las credenciales incorrectas dan un mensaje genérico que no revela si la cuenta existe, y nunca se muestran detalles internos.

### 5.5 Navegación por rol (`js/navegacion.js`, según `GET /yo`)

| Sección | ADMINISTRADOR | OPERADOR | API |
|---|---|---|---|
| Inicio | ✓ | ✓ | `GET /yo` |
| Sedes (todas) | ✓ | — | `GET /sedes` |
| Mi sede | — | ✓ | `GET /sedes/{sede_id}` |
| Mis sesiones (cerrar una o todas) | ✓ | ✓ | `GET` y `DELETE /sesiones` |

- Una ruta de otro rol muestra "Sin permiso". **El backend sigue autorizando cada petición.**
- No se añaden funciones de F5-3 a F5-7.

### 5.6 Pruebas

**Simuladas** (no contactan con Identity Platform):
- `tests/test_frontend_autenticacion.py`, que comprueba:
  - la configuración pública y su validación;
  - la integridad del SDK y del import map;
  - la CSP;
  - la persistencia en memoria;
  - el flujo completo con un adaptador de Firebase falso, ejecutado con `node --test` (se omite si no hay Node.js);
  - el ciclo HTTP de la sesión y la coherencia entre la navegación y la autorización.
- **Chrome headless** contra un servidor local con el verificador simulado: la vista de acceso carga la configuración, el import map y el SDK, e inicializa Auth sin errores de CSP ni de Trusted Types.

**Pendiente con Identity Platform REAL (no ejecutado):**
- inicio de sesión, inscripción y desafío TOTP de extremo a extremo;
- `connect-src` frente a las respuestas reales;
- correo verificado como requisito de la inscripción;
- que reCAPTCHA no esté activado para correo y contraseña (si lo estuviera, la CSP lo bloquearía);
- restricción de la clave de API por dominio.

**Riesgo conocido:** `firebase-app` guarda un registro diario de "heartbeat" en IndexedDB (fecha y agente de usuario, **sin tokens ni credenciales**). No se puede desactivar sin modificar el SDK.

## 6. F5-3: catálogo, inventarios y movimientos

Solo usa la API existente; una prueba exige que cada llamada del frontend exista en el OpenAPI. No cambia reglas de negocio, FEFO, concurrencia, transacciones ni permisos.

| Sección | Funciones | Permisos (los aplica el backend) |
|---|---|---|
| Catálogo | Medicamentos (búsqueda por `texto`), presentaciones (filtro por medicamento), fabricantes y lotes (filtro por presentación). Formularios para crear medicamentos, presentaciones y fabricantes | Lectura: todos. Creación: **solo el administrador** (PN-02.P1 provisional) |
| Inventario | Existencias por (sede, lote) con estado, vencimiento y cantidades física, reservada, disponible y para venta. Filtros por presentación y agotados (en el servidor) y por estado y texto (en el cliente). **Bloqueo y desbloqueo** con motivo y confirmación; muestra las reservas canceladas (PN-01.A) | Administrador: cualquier sede. Operador: solo la suya (C1). Bloqueo y desbloqueo: **solo el administrador** (PN-02.P1 provisional) |
| Movimientos | Historial (50 últimos). **Entradas** con varias líneas. **Salidas** con el lote real elegido por el operador y una **sugerencia FEFO** del backend que se puede aplicar (PN-04). **Ajustes** con motivo de la lista cerrada, observación y reservas a cancelar (PN-08) | Administrador u operador de la sede (`exigir_operacion_en_sede`) |

**Formularios:**
- Validan el formato de `app/schemas/inventario.py` antes de enviar (`js/movimientos-datos.js`): enteros positivos, fecha completa (PN-06), sin lotes repetidos, ajuste distinto de cero y reservas solo en ajustes negativos.
- Piden confirmación en salidas, ajustes, bloqueos y entradas.
- Desactivan el botón durante el envío y muestran el `ErrorLeer` del backend.
- Tras un éxito, recargan las existencias y el historial desde la API, sin calcular cantidades en el cliente.
- **La escritura y la recarga están separadas** (`js/escritura.js`): si el POST se registró pero la recarga falla, se confirma la operación con su identificador, se limpia el formulario y se ofrece «Actualizar datos», que solo recarga (nunca repite el POST). Así ocurre en movimientos, catálogo y bloqueo o desbloqueo.

**Idempotencia** (`js/idempotencia.js`):
- Hay una clave `Idempotency-Key` por operación lógica.
- Se **reutiliza** si se reintenta exactamente la misma petición; un cuerpo distinto genera otra clave, y la clave se descarta tras el éxito.
- No se admite un segundo envío mientras hay uno en curso.
- El backend deduplica con `Idempotent-Replayed` (probado: el mismo movimiento no se duplica).

**Limitaciones (sin decisión de negocio ni endpoint):**
- **Motivos de ajuste:** no hay endpoint que los liste. El frontend usa la lista cerrada aprobada (PN-08) y una prueba exige que coincida con la tabla `motivo_ajuste`.
- **Ajuste con liberación:** el operador escribe los identificadores de las reservas a cancelar. No hay un listado de reservas por sede (pendiente para F5-4).
- **Lotes:** se registran con las entradas; no hay formulario aparte para `POST /lotes`. La corrección de vencimiento (`PATCH /lotes/{id}/vencimiento`, PN-07) no está en la interfaz.
- **Permisos provisionales:** el catálogo y el bloqueo de lotes siguen restringidos al administrador hasta que se decida PN-02.P1.

**Pruebas:**
- `tests/test_frontend_inventarios.py` comprueba:
  - con Node y datos simulados: la idempotencia, los cuerpos de las peticiones y las validaciones;
  - los contratos con el OpenAPI y los motivos frente a la BD;
  - con la API real de pruebas: entrada reintentada sin duplicar, FEFO, salida, ajustes, roles, CSRF, bloqueo y catálogo.
- En Chrome headless, el grafo completo de módulos carga bajo la CSP.
- **Pendiente:** validación visual con sesión real.

## 7. Pendiente

- **Endpoints para fases posteriores:** listado de reservas por sede (F5-4) y catálogo con búsqueda o paginación (F5-3).
- **Por verificar manualmente en navegadores reales:**
  - diseño en móvil y escritorio, y uso con teclado;
  - Firefox y Safari (sin Trusted Types);
  - cookies `__Host-` en `http://localhost`.
- Swagger UI se carga desde la CDN con la versión mayor flotante (`swagger-ui-dist@5`) y sin SRI. Sigue pendiente decidir si `/docs` es público en producción (§8.16).
- **Pruebas de navegador automatizadas** (p. ej. Playwright): exigen aprobar una dependencia.
