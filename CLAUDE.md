# CLAUDE.md — StockAlert Cloud

Guía para Claude Code y para cualquier persona que contribuya al repositorio.
Proyecto académico de Maestría en Computación en la Nube: aplicación web para
administrar el inventario farmacéutico de **tres droguerías de una misma cadena**.

- Alcance, exclusiones, fases y matriz de decisiones (§8):
  [docs/01-alcance.md](docs/01-alcance.md).
- Este archivo distingue tres estados. Respétalos al proponer o implementar:
  - **[APROBADO]**: acordado por el equipo. Es obligatorio.
  - **[PROPUESTA]**: recomendación técnica aún no validada. Se puede usar como
    punto de partida, pero no se presenta como definitiva y requiere
    confirmación antes de implementarse.
  - **[PENDIENTE]**: decisión abierta (ver `PN-xx` / `PT-xx` en
    `docs/01-alcance.md`). No se implementa ni se asume una respuesta.

---

## 1. Autorizaciones y forma de trabajo con Claude [APROBADO]

### Prohibido sin autorización explícita de la persona responsable, en cada ocasión
- Hacer **commits**, **push**, **merge** (en especial a `main`), rebase, cambiar
  de rama, crear o cerrar PR, crear tags o releases.
- **Desplegar** en Google Cloud (Cloud Run u otro servicio) por cualquier medio:
  `gcloud`, consola, scripts o pipelines.
- **Ejecutar manualmente workflows** de GitHub Actions (`gh workflow run`,
  re-ejecuciones, `workflow_dispatch`) o modificar secretos o variables del
  repositorio.
- Crear, modificar o borrar **cualquier recurso de GCP** (proyectos, Cloud SQL,
  Pub/Sub, Scheduler, IAM, Secret Manager, Identity Platform).
- Añadir dependencias, cambiar el esquema de base de datos o crear archivos fuera
  del alcance de la tarea solicitada.

Una autorización vale solo para la acción y el momento en que se dio; no se
extiende a acciones posteriores.

### Forma de trabajo
- Responder y documentar en **español**. El código puede usar identificadores en
  inglés, de forma consistente.
- No sobrescribir `README.md` ni documentos existentes sin necesidad; preferir
  ediciones puntuales.
- **No tomar decisiones de negocio.** Si falta una regla, señalarla y preguntar.
  Las decisiones técnicas nuevas se proponen como ADR (`docs/adr/`), solo cuando
  se solicite crearlo.
- Cambios pequeños y revisables.

## 2. Definición de terminado [APROBADO]

Una funcionalidad **solo** se considera terminada cuando:
1. Cumple todos sus **criterios de aceptación** escritos.
2. Tiene **pruebas automatizadas** que la cubren y que se **ejecutaron y
   pasaron**, en local y en CI cuando exista. Para operaciones de riesgo, esto
   incluye pruebas de concurrencia e idempotencia (sección 6).
3. Superó una **revisión** (de código y de reglas de este archivo) aprobada por
   una persona del equipo **distinta de quien la implementó**. Es el requisito
   general siempre que haya más de un integrante.
   - **Excepción con un único mantenedor:** mientras el proyecto tenga un solo
     integrante, la revisión independiente puede sustituirse por una
     **autorrevisión humana documentada en el PR**. Se exige todo lo siguiente:
     - un comentario en el PR, identificado como autorrevisión del responsable
       y no como aprobación independiente;
     - pruebas locales ejecutadas y aprobadas, con su resultado;
     - CI aprobado sobre el último commit;
     - riesgos y verificaciones pendientes enumerados explícitamente.

     La excepción no relaja el resto de criterios. Deja de aplicarse en cuanto
     se incorpore otro integrante.
4. No introduce secretos en el repositorio y actualiza la documentación
   afectada.

Claude no debe declarar terminada una funcionalidad si no ejecutó las pruebas:
debe informar exactamente qué se ejecutó, con qué resultado y qué falta.

## 3. Stack

### Tecnologías acordadas [APROBADO]
| Capa | Tecnología |
|---|---|
| Backend / API | Python, FastAPI |
| Persistencia | PostgreSQL, SQLAlchemy, Alembic |
| Frontend inicial | HTML, CSS y JavaScript |
| Desarrollo local | Docker |
| Ejecución | Google Cloud Run |
| Base de datos gestionada | Cloud SQL (PostgreSQL) |
| Autenticación | Google Identity Platform |
| Eventos | Pub/Sub con patrón Transactional Outbox |
| Tareas programadas | Cloud Scheduler |
| Secretos | Secret Manager |
| Accesos | IAM |
| Observabilidad | Cloud Logging y Cloud Monitoring |
| Versiones y CI/CD | GitHub y GitHub Actions |

No introducir otras tecnologías de ejecución (otros frameworks, ORM, colas,
caches, frameworks de frontend) sin aprobación.

### Propuestas técnicas [PROPUESTA]
- Herramientas auxiliares: `pytest` (pruebas), `ruff` (lint y formato), `mypy`
  (tipado), Docker Compose (orquestación local), Conventional Commits. Ver PT-07.
- Pydantic para validación (viene incluido con FastAPI).
- Autenticación de GitHub Actions hacia GCP con Workload Identity Federation en
  lugar de llaves JSON. Ver PT-04.

### Pendientes [PENDIENTE]
- Versión de Python y uso de `.python-version` (PT-01).
- Infraestructura como código (PT-05).
- Forma de disparar el despliegue (PT-09).

## 4. Reglas de arquitectura

### Aprobadas [APROBADO]
- **Una sola base de datos PostgreSQL central** para las tres sedes de la misma
  cadena.
- **Catálogo compartido** de medicamentos y presentaciones.
- **Inventario controlado por sede y por lote**, con fechas de vencimiento y
  existencias.
- **Ninguna cantidad disponible puede ser negativa.** Se valida en la aplicación
  **y** en la base de datos (constraints).
- **No se pueden reservar medicamentos vencidos ni bloqueados.** La regla se
  aplica en el servidor, nunca solo en el frontend.
- **Reservas entre sedes sin sobreasignación.**
- **Reservas y movimientos (entradas, salidas, ajustes) protegidos mediante
  transacciones** de base de datos.
- **Trazabilidad** de movimientos y operaciones.
- **Transactional Outbox**: los eventos se registran en la misma transacción que
  el cambio de negocio y se publican a Pub/Sub después; nunca se publica dentro de
  la transacción.
- **Alertas automáticas** por stock mínimo y vencimiento.
- Las **operaciones de riesgo** incluyen pruebas de concurrencia e idempotencia.

### Reservas entre sedes [APROBADO, PN-01]
Detalle y criterios de aceptación R1–R10 en `docs/01-alcance.md` §2.1 y §7.
- Sin traslados físicos: el cliente recoge en la sede que tiene el medicamento
  (sede de recogida).
- Vigencia de **24 horas** desde la creación.
- Estados `ACTIVA`, `COMPLETADA`, `CANCELADA`, `EXPIRADA`. Solo `ACTIVA` admite
  transiciones; los demás son finales.
- Crear una reserva **aparta** unidades (R + q) sin tocar la existencia física.
  Entregar descuenta la física y libera lo reservado (F − q, R − q). Cancelar o
  expirar libera (R − q). Invariantes: 0 ≤ R ≤ F, disponible = F − R ≥ 0.
- **Todo o nada**: sin reservas ni entregas parciales.
- Una reserva puede repartirse entre **varios lotes válidos de la misma sede**.
- Entrega: solo un operador autorizado de la **sede de recogida**.
  Cancelación: un operador autorizado de la **sede solicitante o de recogida**.
- Cada reserva tiene un **código único**; **no se guardan datos personales del
  cliente**.
- Lotes vencidos o bloqueados **no se reservan ni se entregan**.
- Concurrencia con transacciones PostgreSQL; operaciones idempotentes.

### Propuestas técnicas [PROPUESTA]
- Separación lógica de sedes mediante `sede_id` en las tablas de inventario.
- Movimientos **inmutables** (append-only): las correcciones se registran como un
  nuevo ajuste.
- Cada movimiento registra usuario, fecha y hora en UTC, sede, lote, cantidad,
  tipo, motivo y un identificador de correlación.
- Idempotencia mediante la cabecera `Idempotency-Key` en las operaciones que
  modifican stock.
- Consumidores de Pub/Sub idempotentes (entrega *at-least-once*).
- Capas del backend:
  ```
  api (routers FastAPI, esquemas, dependencias de auth)
    → services (casos de uso, reglas de negocio, límites de transacción)
      → repositories (acceso a datos con SQLAlchemy)
        → models (entidades ORM)
  infra (publicador outbox, clientes GCP, configuración)
  ```
  Routers sin lógica de negocio ni SQL; configuración por variables de entorno.
- Fechas y horas como `timestamptz` en UTC; vencimientos como `date`.

### Decisiones de dominio y concurrencia [APROBADO 2026-12-08]
Texto completo, justificación y repercusión en el modelo: `docs/01-alcance.md`
§8.1. Resumen obligatorio:
- **PN-01.A Bloqueo de lote:** siempre permitido. En la misma transacción
  cancela las reservas `ACTIVA` con asignaciones en esa (sede, lote), con motivo
  `LOTE_BLOQUEADO` y referencia al registro del bloqueo.
- **PN-01.B Vigencia:** un lote solo es reservable si sigue vigente al expirar la
  reserva; la entrega vuelve a validarlo.
- **PN-01.C Expiración:** una tarea periódica (Cloud Scheduler) expira las
  reservas vencidas. Toda transición bloquea según PT-02, exige estado `ACTIVA` y
  usa el reloj de la base de datos; si la reserva ya venció, la misma
  transacción la expira y rechaza la operación.
- **PN-01.D / PN-01.E:**
  - crea la reserva un operador de la sede solicitante, sobre otra sede;
  - una presentación por reserva;
  - sin prórroga;
  - sin sustitución de lote.
- **PN-03 Alertas:**
  - mínimo por (sede, presentación), comparado con la cantidad disponible
    vendible;
  - stock mínimo evaluado por eventos del outbox (consumidor de Pub/Sub);
  - conciliación periódica con Cloud Scheduler, que también genera los avisos
    de vencimiento;
  - una sola alerta abierta por objeto y tipo; procesamiento idempotente.
- **PN-04 Lotes:** FEFO automático en reservas. En salidas manuales, el operador
  indica el lote real y el sistema sugiere el FEFO.
- **PN-05 Cantidades:** enteras positivas en la unidad de cada presentación; sin
  venta fraccionada.
- **PN-06 Vencimiento:**
  - vencido desde las 00:00 de su fecha, en la zona horaria única de la cadena;
  - fecha completa obligatoria;
  - **nunca deducir el día** de etiquetas que solo indican mes y año.
- **PN-07 Lote:**
  - identidad (presentación, fabricante, número);
  - un mismo lote con otra fecha de vencimiento se rechaza y se registra; solo
    el administrador lo corrige, con auditoría;
  - existencias y bloqueo por (sede, lote).
- **PN-08 Ajustes:**
  - motivo obligatorio de una lista cerrada, sin flujo de aprobación;
  - una pérdida que afecta unidades reservadas se registra como un *ajuste con
    liberación*: el operador elige qué reservas cancelar (motivo
    `PERDIDA_INVENTARIO`, vinculadas al ajuste) y todo se aplica en una sola
    transacción;
  - si lo cancelado no basta para mantener R ≤ F, se rechaza todo.
- **PN-09 Regulatorio:** indicadores en el catálogo. Los medicamentos de
  **control especial** quedan fuera de entradas, salidas, ajustes y reservas.
- **PT-02 Concurrencia:**
  - `SELECT … FOR UPDATE` con orden global: **existencias y después reservas**,
    ambas por identificador;
  - `READ COMMITTED`;
  - F y R como columnas con restricciones (F ≥ 0, 0 ≤ R ≤ F);
  - `lock_timeout` y un reintento acotado ante interbloqueo;
  - prueba de conciliación entre R y las asignaciones activas.

### Reglas de cierre de la fase 1 [APROBADO 2026-12-08]
Detalle en `docs/01-alcance.md` §8.7.
- **PN-13 Presentaciones inactivas:**
  - no se venden ni se entregan mediante reservas;
  - no se desactivan mientras tengan reservas `ACTIVA` (comprobación
    transaccional);
  - desactivar no elimina existencias, movimientos ni historial.
- **PN-08.P1 Ajustes sobre existencias no vendibles** (lote vencido o bloqueado,
  presentación inactiva):
  - solo ajustes **negativos**, con motivo obligatorio y auditoría;
  - nunca cantidades negativas; si afectan reservas, ajuste con liberación
    (PN-08);
  - no habilitan ventas ni reservas. Control especial sigue excluido.
- **PN-09.P1, cadena de frío:**
  - excluida de ventas comerciales y de nuevas reservas;
  - visible en consultas administrativas, con `disponible_para_venta` = 0;
  - disponibilidad y FEFO respetan la exclusión;
  - sin controles de temperatura simulados ni afirmaciones de cumplimiento.

### API de reservas, fase 2 [APROBADO 2026-12-09]
Detalle en `docs/01-alcance.md` §8.8.
- **D1 Consulta:** administrador global y operadores de la sede solicitante o
  de recogida; una tercera sede no consulta.
- **D2 Creación:** solo un operador de la sede solicitante (la suya), sobre otra
  sede. El administrador **no** crea reservas. Se aplica en el servicio.
- **D3 Entrega y cancelación:** sin cambios y sin excepciones administrativas.
- **D4 Vencida:** el GET muestra `vencida` calculado con el reloj de la BD; no
  es el estado persistido y el GET nunca modifica la reserva.
- **D5 Búsqueda por código:** con los permisos de D1; sin exponer reservas de
  otras sedes.
- La expiración periódica automática sigue pendiente (PN-01.C.P1); existe solo
  un comando manual (`python -m scripts.expirar_reservas`).

### Pendientes; no asumir [PENDIENTE]
- **Valores de parámetros** (`docs/01-alcance.md` §8.5):
  - intervalo de la tarea de expiración;
  - responsable de las fechas con solo mes y año.
- **PN-09.P1 (venta bajo fórmula):** si se operan esos medicamentos. La parte
  de cadena de frío ya está aprobada.
- **PN-02.P1:** permisos por operación que PN-02 no define: bloqueo y desbloqueo
  de lotes y catálogo (los umbrales ya están aprobados).
- **PN-12**, y las decisiones técnicas PT-01 y PT-04 a PT-09
  (`docs/01-alcance.md` §8.3).

## 5. Seguridad [APROBADO salvo indicación]

- **Identity Platform autentica; la API autoriza** mediante roles (`administrador`,
  `operador`) y **permisos por sede**. La API valida el token en cada petición.
- **No almacenar contraseñas** (ni sus hashes) de empleados en PostgreSQL.
- **No almacenar datos personales de clientes** en el MVP; las reservas se
  identifican por un código único.
- **Nunca** subir a GitHub credenciales, llaves de cuentas de servicio, tokens,
  archivos `.env`, cadenas de conexión reales ni cualquier otro secreto. El
  repositorio se trata como **público**.
  - Solo se versiona `.env.example`, con valores ficticios.
  - En la nube, los secretos viven en Secret Manager.
  - Si se detecta un secreto expuesto, detenerse y avisar: debe revocarse, no
    basta con borrarlo del historial.
- IAM con mínimo privilegio y cuentas de servicio por componente [PROPUESTA].
- Validar toda entrada; SQL siempre parametrizado mediante SQLAlchemy.
- No registrar tokens ni secretos en logs.
- **Permisos de reservas [APROBADO]**: entrega solo por operador autorizado de la
  sede de recogida; cancelación por operador autorizado de la sede solicitante o
  de recogida; creación solo por operador de la sede solicitante (D2); consulta
  por el administrador o por operadores de la sede solicitante o de recogida (D1).
- **Permisos por rol [APROBADO, PN-02]:**
  - **Administrador global** (todas las sedes).
  - **Operador vinculado a exactamente una sede** en el MVP.
  - Las asignaciones usuario–sede–rol se guardan en PostgreSQL, vinculadas al
    `uid` de Identity Platform.
  - **El backend verifica rol y sede en cada petición**; el frontend solo oculta
    opciones.
  - Umbrales de stock mínimo: solo el administrador global [APROBADO 2026-12-10].
  - Pendiente: quién puede bloquear o desbloquear lotes y quién administra el
    catálogo (`docs/01-alcance.md` §8.5, PN-02.P1).
- **`AUTH_MODE=dev` solo en local y pruebas [APROBADO, fase 3 C2]**
  (`docs/01-alcance.md` §8.10): se rechaza con `ENVIRONMENT=cloud` o con
  variables de Cloud Run; `identity_platform` exige `GCP_PROJECT_ID`; sin
  emulador en la nube; `X-Usuario-Uid` nunca sustituye al Bearer.
- **Adaptador Bearer [fase 3 C3]** (`docs/01-alcance.md` §8.11 y
  `docs/fase3-autenticacion.md`): en `identity_platform`, `Authorization:
  Bearer` (desde C6, solo en `POST /sesiones`) → verificador inyectado explícitamente en `create_app` → usuario
  activo con rol y sede en PostgreSQL. Los verificadores simulados viven en
  `tests/` y solo se aceptan con `ENVIRONMENT=test` fuera de Cloud Run.
- **Verificador real [fase 3 C4]** (`docs/01-alcance.md` §8.12):
  `firebase_admin.auth.verify_id_token()` con ADC y `GCP_PROJECT_ID`; nunca un
  verificador JWT propio ni tokens decodificados sin firma. Sin emulador con el
  verificador real. Desde C6, `check_revoked=True` (solo al crear sesiones).
- **MFA TOTP obligatorio [fase 3 C5]** (`docs/01-alcance.md` §8.13): en
  `identity_platform`, todo endpoint protegido exige
  `firebase.sign_in_second_factor == "totp"` en el token verificado (403
  `MFA_REQUERIDO` si no), para todos los roles. Nunca confiar en declaraciones
  del cliente ni generar o verificar códigos TOTP en el backend.
- **Sesiones de servidor [fase 3 C6]** (`docs/01-alcance.md` §8.14): el Bearer
  solo se acepta en `POST /sesiones` (ID token con TOTP y `auth_time` ≤ 5 min);
  el resto de endpoints exige la cookie `__Host-` (Secure, HttpOnly,
  SameSite=Strict) y `X-CSRF-Token` en métodos no seguros. Inactividad máxima de
  15 minutos con el reloj de la BD, sin renovar sesiones vencidas; secretos solo
  como SHA-256; revocación individual y total.
- **Auditoría de seguridad [fase 3 C7]** (`docs/01-alcance.md` §8.15): sesiones,
  rechazos de inicio de sesión verificados, CSRF y escrituras denegadas se
  registran en `operacion_auditoria`. Nunca auditar tokens, cookies, CSRF,
  contraseñas ni secretos TOTP (`auditar` rechaza esas claves).
- **Superficie pública [fase 3 C8]** (`docs/01-alcance.md` §8.16): solo
  `GET /salud`, `/docs`, `/openapi.json` y `POST /sesiones` son públicas; toda
  ruta nueva debe depender de `obtener_actor` (las pruebas recorren el OpenAPI).
  Desde F5-1 también son públicos los estáticos de `/app/`, solo de lectura y
  sin datos, y desde F5-2 `GET /configuracion-frontend` (sin secretos).
- **Administración de identidades [fase 3 C9]** (`docs/01-alcance.md` §8.17):
  solo en el servicio PRIVADO (`app/admin/`), que revalida sesión, CSRF y
  administrador global. El servicio público nunca importa `app.admin` ni llama a
  la gestión de cuentas de Identity Platform. Nunca crear un bypass de MFA ni
  una recuperación automática del último administrador.
- **IAM y base de datos [fase 3 C10]** (`docs/fase3-iam-despliegue.md`): una
  cuenta de servicio por componente; la aplicación nunca es propietaria de las
  tablas ni tiene DELETE, TRUNCATE o DDL (`scripts/sql/roles_produccion.sql`).
  Al añadir una tabla, actualizar ese script (la prueba lo exige).
- **Stock mínimo [APROBADO 2026-12-10, fase 4 F4-1]** (`docs/01-alcance.md`
  §8.19): alerta abierta si disponible vendible ≤ mínimo; se cierra si es mayor
  o si se elimina el umbral. Nunca inventar umbrales.
- **Decisiones de la fase 4 [APROBADO 2026-12-10]** (`docs/01-alcance.md` §8.20):
  vencimiento a 30 días por (sede, lote) contando toda existencia física y
  cerrando solo sin unidades; conciliación diaria; zona `America/Bogota`;
  alertas solo en la aplicación (sin correo); publicador como Cloud Run Job
  cada 5 minutos y consumidor Cloud Run privado con Pub/Sub push autenticado.
- **API de alertas y umbrales [fase 4 F4-5]**: lectura por sede con
  `exigir_lectura_sede`; fijar umbrales solo el administrador global
  (`exigir_admin_global`). No añadir cierre manual de alertas sin una regla aprobada.
- **Integración de eventos [fase 4, PT-03 APROBADO 2026-12-10]**
  (`docs/fase4-eventos-despliegue.md`): publicador como Cloud Run Job
  (`scripts/publicar_outbox.py`) y consumidor push en el servicio PRIVADO
  `app/worker/` (OIDC verificado en la aplicación, falla cerrada sin
  configuración, ACK solo tras el commit). El servicio público nunca importa
  `app.worker` ni expone el endpoint push.
- **Retención [APROBADO 2026-12-10, PN-11]** (`docs/01-alcance.md` §8.21):
  `outbox_evento`, `evento_procesado`, `alerta` y `operacion_auditoria` se
  conservan durante todo el MVP. Durante el MVP académico no se implementan
  purgas o eliminaciones automáticas ni infraestructura adicional de retención;
  una decisión posterior al MVP podrá revisarlo. No auditar individualmente las
  consultas ordinarias de inventario; mantener la auditoría de negocio y
  seguridad existente. Revisión mensual del crecimiento. La auditoría de
  lecturas denegadas es una cuestión independiente, aún no decidida. Siguen pendientes los parámetros
  de Pub/Sub y la retención de respaldos de Cloud SQL (no forman parte de PN-11).
- **Frontend [fase 5 F5-1]** (`docs/fase5-frontend.md`, `docs/01-alcance.md` §8.22):
  - HTML, CSS y JavaScript con ES Modules, sin frameworks, servidos en `/app/`
    desde el mismo origen;
  - `GET /yo` solo devuelve `usuario_id`, `uid`, `rol` y `sede_id`;
  - CSP restrictiva sin `unsafe-inline` en scripts (en `/docs`, por hash);
  - nunca `innerHTML`, `eval` ni almacenamiento de tokens en el navegador;
  - CSRF desde la cookie `__Host-stockalert-csrf`.
- **Autenticación del frontend [fase 5 F5-2, autorizado 2026-12-10]**
  (`docs/fase5-frontend.md` §5):
  - SDK web de Firebase 13.5.0 copiado sin modificar en `app/static/vendor/`,
    con hash verificado; no actualizarlo sin volver a verificarlo;
  - `initializeAuth` con `inMemoryPersistence` y sin popups ni redirecciones;
  - `POST /sesiones` solo tras el desafío TOTP; después, `signOut` de Firebase;
  - la CSP solo admite `identitytoolkit` y `securetoken` y el hash del import map;
  - la navegación por rol solo oculta opciones: FastAPI autoriza.
- **Inventarios en el frontend [fase 5 F5-3]** (`docs/fase5-frontend.md` §6):
  - solo endpoints existentes (una prueba lo exige con el OpenAPI);
  - `Idempotency-Key` por operación lógica, reutilizada solo en reintentos
    idénticos;
  - recargar las cantidades desde la API, nunca calcularlas en el cliente;
  - la lista de motivos de ajuste debe coincidir con `motivo_ajuste`.
- **Frontend F5-4 a F5-7** (`docs/fase5-frontend.md` §7 a §10):
  - `GET /reservas` es de solo lectura, con los permisos de D1 en el servicio;
  - toda escritura de una vista pasa por `registrar` (`js/escritura.js`), y
    una prueba lo exige;
  - la administración de empleados solo usa el intermediario público C9;
  - las alertas no tienen cierre manual ni otros canales (PN-10).
- **Lectura por sede [APROBADO 2026-12-10, fase 3 C1]** (`docs/01-alcance.md`
  §8.9):
  - la disponibilidad comercial (`GET /disponibilidad`) es visible entre las
    tres sedes;
  - el inventario detallado por lote, los movimientos y la sugerencia FEFO solo
    los consultan el administrador (todas las sedes) y el operador de esa sede
    (`exigir_lectura_sede`, aplicada en los servicios);
  - la autorización precede a la comprobación de existencia de la sede: un
    operador recibe 403 para una sede ajena o inexistente.

## 6. Pruebas

### Aprobado [APROBADO]
- Las operaciones de riesgo (reservas, salidas, ajustes) deben tener pruebas de:
  - **Concurrencia**: solicitudes simultáneas sobre el mismo inventario no pueden
    sobreasignar ni dejar cantidades disponibles negativas.
  - **Idempotencia**: repetir la misma operación no duplica su efecto.
- Pruebas de las reglas: lote vencido, lote bloqueado, cantidad insuficiente,
  sede no autorizada.
- Las reservas deben cubrir los criterios R1–R10 de `docs/01-alcance.md` §7,
  incluidas las carreras entre entrega, cancelación y expiración.
- Ninguna funcionalidad está terminada sin pruebas ejecutadas (sección 2).

### Propuesta [PROPUESTA]
- Pruebas de integración contra **PostgreSQL real** en Docker, no SQLite, para
  que bloqueos y constraints se comporten como en producción.
- Pruebas del outbox: el evento existe si y solo si la transacción se confirmó.
- CI en cada PR con lint, tipado y pruebas; no integrar con pruebas fallando.

## 7. Convenciones [PROPUESTA]

- Todo cambio de esquema pasa por migraciones de Alembic, revisadas antes de
  aplicarse; nunca `create_all()` en producción.
- Commits con Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:`, `test:`).
- Documentación en `docs/`; decisiones arquitectónicas en `docs/adr/`.

## 8. Fuera del alcance del MVP [APROBADO]

No implementar: **inteligencia artificial en la operación de inventario,
facturación, historias clínicas ni transferencias logísticas complejas**.
Excepción acordada el 2026-12-11: el Job separado `ia_precios/` (comparación de
precios con competidores simulados mediante Gemini). Solo escribe en
`precio_competidor`; la API alerta cuando el precio de venta supera a la competencia. Otras exclusiones sugeridas, aún por
validar, están en [docs/01-alcance.md](docs/01-alcance.md).

## 9. Documentación académica [APROBADO]

El trabajo se documenta en seis apartados: **identificación, descripción del
proyecto, objetivos, ADR, stack tecnológico y diagrama/capas arquitectónicas**.
