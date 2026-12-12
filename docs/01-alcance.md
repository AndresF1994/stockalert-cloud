# 01 — Alcance del proyecto

**Proyecto:** StockAlert Cloud
**Contexto:** Maestría en Computación en la Nube — proyecto académico
**Estado:** Borrador revisado (2026-12-08). Contiene requisitos confirmados y
propuestas pendientes de validación, marcadas en cada sección.

Convención:
- **Confirmado / Aprobado**: acordado por el equipo.
- **Propuesta**: sugerencia aún no validada.
- **PN-xx / PT-xx**: identificador de una decisión de negocio (PN) o técnica
  (PT). Su estado (APROBADO o PENDIENTE) figura en la matriz de la sección 8.

## 1. Propósito

StockAlert Cloud es una aplicación web para administrar el inventario
farmacéutico de **tres droguerías de una misma cadena**. Permite controlar
existencias por sede y por lote, registrar movimientos de forma trazable,
consultar disponibilidad en otras sedes, reservar unidades entre sedes sin
sobreasignación y generar alertas automáticas por stock mínimo y vencimiento,
sobre servicios gestionados de Google Cloud.

## 2. Requisitos funcionales confirmados

| # | Requisito |
|---|---|
| RF1 | Catálogo compartido de medicamentos y presentaciones |
| RF2 | Inventarios independientes por sede |
| RF3 | Gestión de lotes, fechas de vencimiento y existencias |
| RF4 | Registro transaccional de entradas, salidas y ajustes |
| RF5 | Consulta de disponibilidad en otras droguerías |
| RF6 | Reservas entre sedes sin permitir sobreasignación |
| RF7 | Autenticación y permisos de administrador y operador |
| RF8 | Alertas automáticas por stock mínimo y vencimiento |
| RF9 | Trazabilidad de movimientos y operaciones |

### Reglas confirmadas
- Una base de datos PostgreSQL central para las tres sedes.
- Inventario controlado por sede y lote.
- Ninguna cantidad disponible puede ser negativa.
- No se pueden reservar medicamentos vencidos ni bloqueados.
- Reservas y movimientos protegidos mediante transacciones de base de datos.
- Las operaciones de riesgo incluyen pruebas de concurrencia e idempotencia.
- Identity Platform autentica; la API autoriza mediante roles y permisos por
  sede.
- No se almacenan contraseñas de empleados en PostgreSQL.
- No se suben credenciales ni secretos al repositorio.
- Eventos publicados mediante Transactional Outbox hacia Pub/Sub.

### Roles confirmados
- **Administrador** y **Operador**, con permisos evaluados **por sede**.
- Permisos concretos aprobados en PN-02 (sección 8.1): **administrador global**;
  **operador vinculado a una sola sede**; el backend verifica rol y sede en cada
  petición.

### 2.1 Reservas entre sedes — reglas aprobadas (PN-01)

**Escenario:** un cliente pregunta por un medicamento en una sede donde no está
disponible. Un operador consulta las otras sedes y crea una reserva en la sede
que sí lo tiene. El cliente recoge el medicamento allí.

**Aprobado por el equipo (2026-12-08):**

1. **Sin traslados físicos.** El cliente recoge el medicamento en la sede donde
   está disponible (sede de recogida).
2. **Vigencia de 24 horas** desde la creación de la reserva.
3. **Estados:** `ACTIVA`, `COMPLETADA`, `CANCELADA` y `EXPIRADA`. `ACTIVA` es el
   único estado no final; las transiciones solo parten de `ACTIVA`.
4. La reserva **aparta** existencias **sin descontar la cantidad física**.
5. La **entrega** descuenta la existencia física y libera la cantidad reservada.
6. La **cancelación** y la **expiración** liberan las unidades apartadas.
7. **No se aceptan reservas ni entregas parciales** (todo o nada).
8. Una reserva puede **asignarse a varios lotes válidos de la misma sede**.
9. La **entrega** la confirma un operador autorizado de la **sede de recogida**.
10. La **cancelación** la puede realizar un operador autorizado de la **sede
    solicitante** o de la **sede de recogida**.
11. Cada reserva tiene un **código único**. **No se almacenan datos personales
    del cliente** en el MVP.
12. **Los lotes vencidos o bloqueados no pueden reservarse ni entregarse.**
13. La concurrencia se controla mediante **transacciones PostgreSQL** y
    **operaciones idempotentes**.

**Efecto sobre las cantidades** (por lote y sede; F = física, R = reservada,
D = disponible = F − R, considerando solo lotes no vencidos ni bloqueados):

| Transición | F | R | D |
|---|---|---|---|
| Crear (q) | = | +q | −q |
| Entregar (q) | −q | −q | = |
| Cancelar o expirar (q) | = | −q | +q |

Invariantes: 0 ≤ R ≤ F y D ≥ 0 en todo momento.

**Casos complementarios de PN-01** (aprobados el 2026-12-08; el detalle de cada
uno está en la sección 8.1):

| ID | Caso | Resolución aprobada |
|---|---|---|
| PN-01.A | Bloqueo sobrevenido de un lote con reservas activas | El bloqueo cancela en la misma transacción las reservas activas afectadas (motivo `LOTE_BLOQUEADO`) |
| PN-01.B | Lote que vence durante la vigencia de la reserva | Solo son reservables los lotes que siguen vigentes al expirar la reserva; la entrega vuelve a validar |
| PN-01.C | Resolución transaccional de las expiraciones | Tarea periódica + comprobación en cada transición, con el orden de bloqueo de PT-02 |
| PN-01.D | Permisos para crear la reserva | Un operador de la sede solicitante, sobre otra sede de recogida (PN-02) |
| PN-01.E | Detalles de la reserva | Una presentación por reserva; solo entre sedes distintas; sin prórroga; sin sustitución de lote |

## 3. Decisiones aprobadas y propuestas pendientes

- Las decisiones PN-01 a PN-09 y PT-02 están **aprobadas** (2026-12-08); su
  contenido está en la **matriz de la sección 8.1**.
- Las reglas de cierre de la fase 1 (PN-13, PN-08.P1 y la parte de cadena de
  frío de PN-09.P1) están **aprobadas** (2026-12-08); ver la sección 8.7.
- Las decisiones D1–D5 de la API de reservas (fase 2) están **aprobadas**
  (2026-12-09); ver la sección 8.8.
- La política de lectura por sede de la fase 3 (cambio C1) está **aprobada**
  (2026-12-10); ver la sección 8.9.
- Los parámetros sin valor definido están en la sección 8.5, y las demás
  decisiones pendientes en la sección 8.3. Ninguna propuesta se implementa hasta
  que se apruebe.
- Las propuestas técnicas generales (por ejemplo, movimientos inmutables cuyas
  correcciones se registran como ajustes) están en `CLAUDE.md` §4.

## 4. Requisitos no funcionales

**Confirmados**
- Consistencia transaccional en inventario y reservas (PostgreSQL).
- Seguridad: sin contraseñas en la base de datos y sin secretos en el
  repositorio; secretos en Secret Manager; accesos con IAM.
- Sin datos personales de clientes en el MVP.
- Observabilidad con Cloud Logging y Cloud Monitoring.
- Versiones, pruebas y despliegue apoyados en GitHub y GitHub Actions.
- Pruebas de concurrencia e idempotencia en operaciones de riesgo.

**Propuestos**
- IAM con mínimo privilegio y una cuenta de servicio por componente.
- Logs estructurados con identificador de correlación.

## 5. Exclusiones

### Acordadas (fuera del MVP)
- Inteligencia artificial **dentro de la operación de inventario** (reservas, movimientos,
  alertas). Excepción acordada el 2026-12-11: el Job separado `ia_precios` compara
  precios con competidores **simulados** usando Gemini; solo escribe en `precio_competidor`, y
  la vista Precios alerta cuando el precio de venta supera a la competencia.
- Facturación.
- Historias clínicas.
- Transferencias logísticas complejas.
- Traslados físicos de mercancía entre sedes (aprobado con PN-01).
- Datos personales de clientes (aprobado con PN-01).
- Venta fraccionada, por ejemplo tabletas sueltas de un blíster (aprobado con
  PN-05).
- Operación de medicamentos de control especial: entradas, salidas, ajustes y
  reservas se rechazan (aprobado con PN-09).
- Venta y nuevas reservas de presentaciones con **cadena de frío** (aprobado
  con PN-09.P1, sección 8.7). La situación de los de venta bajo fórmula sigue
  pendiente (PN-09.P1).

### Sugeridas, pendientes de validación (PN-12)
- Funciones clínicas o de pacientes en general (fórmulas médicas, datos de
  pacientes), como extensión de la exclusión de historias clínicas.
- Integración con proveedores, órdenes de compra o ERP externos.
- Aplicación móvil nativa.
- Multi-cadena / multi-tenant.
- Modo sin conexión.
- Notificaciones por SMS o WhatsApp.

## 6. Fases (propuesta)

| Fase | Objetivo | Entregables principales |
|---|---|---|
| **0. Fundamentos** | Repositorio y documentación base | `CLAUDE.md`, `.gitignore`, alcance; luego identificación, objetivos, ADR, stack y diagrama de capas |
| **1. Núcleo de datos y API local** | Modelo e inventario en local | Docker (API + PostgreSQL), modelo SQLAlchemy, migraciones Alembic, catálogo, sedes, lotes y movimientos, con pruebas |
| **2. Reservas y concurrencia** | Reservas seguras entre sedes | Reservas transaccionales e idempotentes; pruebas de concurrencia e idempotencia |
| **3. Seguridad** | Autenticación y autorización | Integración con Identity Platform, roles por sede, auditoría (estrategia local: PT-08) |
| **4. Eventos y alertas** | Procesamiento asíncrono confiable | Outbox, publicador a Pub/Sub, alertas con Pub/Sub y Cloud Scheduler (diseño según PN-03) |
| **5. Frontend inicial** | Interfaz web | HTML/CSS/JS para inventario, movimientos, disponibilidad, reservas y alertas |
| **6. Nube y CI/CD** | Despliegue en GCP | Cloud Run, Cloud SQL, Secret Manager, IAM, GitHub Actions, Logging y Monitoring |
| **7. Cierre académico** | Evidencia y sustentación | Documento en seis apartados, diagramas, resultados de pruebas, demo |

- Cada fase se aprueba antes de iniciar la siguiente.
- La fase 1 no empieza hasta resolver las decisiones marcadas como bloqueantes
  del modelo en la sección 8.
- **Despliegue:** ningún despliegue en Cloud Run ni cambio en recursos de GCP se
  realiza sin autorización explícita del equipo, sea manual o mediante GitHub
  Actions. El mecanismo de disparo y aprobación está pendiente (PT-09).

## 7. Criterios de aceptación del MVP

1. Ninguna combinación de operaciones concurrentes produce cantidades disponibles
   negativas ni reservas por encima de lo disponible.
2. Un lote vencido o bloqueado nunca es reservable ni entregable.
3. Cada cambio de inventario tiene un registro trazable asociado.
4. Un usuario no puede realizar operaciones en una sede para la que no tiene
   permiso.
5. Las alertas de stock mínimo y vencimiento se generan sin intervención manual.
6. No existe ningún secreto en el repositorio.
7. El pipeline de CI ejecuta las pruebas automáticamente. El despliegue en Cloud
   Run se realiza mediante el pipeline **solo tras autorización explícita**
   (PT-09).

### Criterios de aceptación de reservas (aprobados con PN-01)
- R1. Si D ≥ q en lotes válidos de la sede de recogida, crear una reserva de q la
  deja `ACTIVA`, con F sin cambios, R + q y D − q, un código único y expiración
  a las 24 horas de su creación.
- R2. Si D < q, la reserva se rechaza sin modificar R en ningún lote (no hay
  reservas parciales).
- R3. Con D = 5, dos reservas simultáneas de 4 dan exactamente una exitosa y una
  rechazada. Con D = 10 y 20 peticiones simultáneas de 1 unidad, se crean
  exactamente 10 reservas.
- R4. Una reserva puede repartirse entre varios lotes válidos de la misma sede;
  la suma asignada es igual a q.
- R5. Si los únicos lotes con existencias de la presentación en la sede de
  recogida están vencidos o bloqueados, la reserva se rechaza sin modificar R
  (caso concreto del criterio general 2).
- R6. La entrega, confirmada por un operador autorizado de la sede de recogida,
  produce F − q y R − q, registra una salida vinculada a la reserva y pasa la
  reserva a `COMPLETADA`. No hay entregas parciales.
- R7. La cancelación (sede solicitante o de recogida) y la expiración producen
  R − q y D + q, con F sin cambios.
- R8. Toda transición sobre una reserva `COMPLETADA`, `CANCELADA` o `EXPIRADA`
  se rechaza sin efectos.
- R9. Repetir una operación con la misma clave de idempotencia no duplica su
  efecto; repetir la entrega no genera una segunda salida.
- R10. La reserva no almacena datos personales del cliente.

## 8. Matriz de decisiones

El equipo aprobó el 2026-12-08 todas las decisiones de la matriz 8.1, tal como
están redactadas. Los valores de parámetros que aún no se han definido figuran en
la sección 8.5 y no deben asumirse.

### 8.1 Matriz final

| ID | Recomendación para revisión | Justificación | Riesgo | Repercusión en el modelo de datos | Estado |
|---|---|---|---|---|---|
| PN-01 | Las 13 reglas de la sección 2.1 | Aprobadas por el equipo el 2026-12-08 | — | Reserva (código único, sede solicitante, sede de recogida, presentación, cantidad, estado, creación, expiración y cierre); asignación reserva–lote; salida vinculada a la reserva | **APROBADO** (2026-12-08), con PN-01.A a PN-01.E |
| PN-01.A | Bloquear un lote siempre está permitido. En la misma transacción se cancelan **todas** las reservas `ACTIVA` con asignaciones en esa existencia (sede, lote), con motivo `LOTE_BLOQUEADO` y referencia al registro del bloqueo | La seguridad sanitaria prevalece; la operación es atómica y trazable; reasignar a otro lote añadiría complejidad | Un cliente encuentra su reserva cancelada; el aviso depende de PN-10 | Registro de bloqueos y desbloqueos (quién, cuándo, motivo); motivo de cierre de la reserva y referencia a la operación que la causó | **APROBADO** (2026-12-08) |
| PN-01.B | Un lote solo es reservable si sigue vigente (según PN-06) en el momento en que expirará la reserva. La entrega vuelve a validar la vigencia | Evita reservas que no podrán entregarse | Los lotes a punto de vencer no son reservables | Ninguna estructural; índice por fecha de vencimiento | **APROBADO** (2026-12-08) |
| PN-01.C | Una tarea periódica (Cloud Scheduler, por ejemplo cada 5 minutos) expira las reservas vencidas. Toda transición (entrega, cancelación, expiración) bloquea en el orden de PT-02, exige estado `ACTIVA` y compara la hora límite con el reloj de la base de datos. Si la reserva ya venció, esa misma transacción la pasa a `EXPIRADA` y rechaza la operación solicitada | Solo una transición puede ganar, sin carreras entre entrega, cancelación y expiración; es idempotente | Las unidades quedan apartadas hasta un intervalo de la tarea después de la hora límite | Fecha de expiración indexada; quién cerró la reserva (usuario o sistema) | **APROBADO** (2026-12-08) |
| PN-01.D | Se resuelve con PN-02: crea la reserva un operador cuya sede es la solicitante, sobre otra sede de recogida | Coherente con las reglas aprobadas 9 y 10 | — | Sede solicitante y sede de recogida en la reserva | **APROBADO** (2026-12-08) |
| PN-01.E | Una presentación por reserva; solo entre sedes distintas; sin prórroga; sin sustitución de lote en la entrega | Cada punto elimina estados y validaciones | Varios códigos si el cliente pide varios productos; el lote físico puede diferir del asignado | La reserva tiene una sola presentación (sin líneas) | **APROBADO** (2026-12-08) |
| PN-02 | **Administrador global**. **Operador vinculado a exactamente una sede** en el MVP. Las asignaciones usuario–sede–rol se guardan en PostgreSQL, vinculadas al `uid` de Identity Platform. El **backend verifica rol y sede en cada petición**; el frontend solo oculta opciones | Los permisos son auditables y cambian sin depender de que se renueve el token | El administrador concentra privilegios (se mitiga con auditoría); una consulta adicional por petición | Usuario (uid externo, sin contraseña); asignación usuario–sede–rol | **APROBADO** (2026-12-08) |
| PN-03 | Mínimo por **(sede, presentación)**, comparado con la **cantidad disponible vendible** (excluye vencidos, bloqueados y reservados). **Stock mínimo por eventos**: cada cambio de inventario deja un evento en el outbox y un consumidor de Pub/Sub reevalúa esa sede y presentación. **Conciliación periódica** con Cloud Scheduler (diaria), que además genera las alertas de vencimiento. La anticipación del aviso de vencimiento es un parámetro global cuyo valor fija el equipo. Una sola alerta abierta por objeto y tipo; se cierra cuando la condición desaparece | El stock cambia por eventos y el vencimiento por el paso del tiempo; la conciliación cubre eventos perdidos | Más componentes (consumidor y publicador, PT-03); duplicados por entrega *at-least-once*, resueltos con procesamiento idempotente | Mínimo por (sede, presentación); parámetro global de anticipación; alerta (tipo, sede, presentación o lote, estado, fechas de apertura y cierre) con unicidad de alerta abierta | **APROBADO** (2026-12-08) |
| PN-04 | **Reservas:** FEFO automático (vencimiento más próximo; empate por identificador). **Salidas manuales:** el operador indica el lote que realmente sale y el sistema sugiere el FEFO | Reduce mermas y registra el lote físico real | El operador puede ignorar la sugerencia | Ninguna estructural; índice (sede, presentación, vencimiento) | **APROBADO** (2026-12-08) |
| PN-05 | Cantidades **enteras positivas en la unidad de cada presentación**. **La venta fraccionada queda excluida del MVP** (sección 5) | Es lo más simple y no tiene redondeos | Si la cadena fracciona, el inventario no reflejará la realidad | Unidad definida en la presentación; cantidades enteras con restricción > 0 en movimientos | **APROBADO** (2026-12-08) |
| PN-06 | Un lote está vencido **desde las 00:00 de su fecha de vencimiento**, en la **zona horaria única de la cadena** (un parámetro cuyo valor confirma el equipo). El sistema exige una **fecha completa** y **no deduce el día** cuando la etiqueta solo indica mes y año: la fecha que se registra la determina el responsable designado por la cadena, fuera del sistema | Es el criterio conservador y no inventa reglas regulatorias | Se pierde un día de venta; depende de un procedimiento externo | Vencimiento como fecha obligatoria; parámetro de zona horaria | **APROBADO** (2026-12-08) |
| PN-07 | Lote único por **(presentación, fabricante, número de lote)**, con la fecha de vencimiento como atributo. Si llega un lote con la misma identidad y **otra fecha**, se rechaza y queda registrado; solo el administrador corrige la fecha, con auditoría. Existencias y bloqueo por (sede, lote) | El mismo lote puede estar en varias sedes; facilita los retiros; detecta errores de digitación | Un error de digitación frena la entrada hasta que se corrige | Entidad fabricante; lote con unicidad compuesta; existencia única por (sede, lote) | **APROBADO** (2026-12-08) |
| PN-08 | Ajustes con **motivo obligatorio de una lista cerrada** (y observación si el motivo es "otro"), sin flujo de aprobación, auditados. **Pérdida que afecta unidades reservadas:** una sola operación de *ajuste con liberación*. El operador de la sede de recogida indica qué reservas cancelar; en una transacción se cancelan (motivo `PERDIDA_INVENTARIO`, vinculadas al ajuste) y se aplica el ajuste. Si lo cancelado no basta para mantener R ≤ F, se rechaza todo | Nunca hay saldos negativos; todo queda trazado; el sistema no elige qué cliente pierde su reserva | Requiere que el operador elija (la interfaz lista las reservas afectadas); posible error humano | Catálogo de motivos de ajuste; relación entre el ajuste y las reservas canceladas; motivo de cierre de la reserva | **APROBADO** (2026-12-08) |
| PN-09 | Indicadores en el catálogo: control especial, venta bajo fórmula, cadena de frío y registro sanitario. Las presentaciones de **control especial quedan fuera de todos los flujos operativos** del MVP (entradas, salidas, ajustes y reservas se rechazan). **El equipo decide** (PN-09.P1) si las de venta bajo fórmula y cadena de frío se operan con verificación física fuera del sistema o también se excluyen | No simula controles que el MVP no implementa | Reduce el catálogo operable; la normativa real no se verificó | Indicadores regulatorios en el catálogo; validación en los servicios | **APROBADO** (2026-12-08) |
| PT-02 | `SELECT … FOR UPDATE` con un **orden global determinista**: primero las existencias (por identificador) y después las reservas (por identificador). Como las asignaciones de una reserva no cambian, se leen sin bloqueo para saber qué existencias bloquear y luego se revalida el estado. Aislamiento `READ COMMITTED`; F y R como columnas con restricciones (F ≥ 0, 0 ≤ R ≤ F); `lock_timeout` y un reintento acotado ante interbloqueo | Explícito, admite varios lotes con FEFO y es explicable académicamente; las restricciones son la última barrera | Contención en lotes muy demandados (improbable con 3 sedes); R puede desincronizarse de las asignaciones, por lo que se requiere una prueba de conciliación | F y R en la existencia con restricciones; existencia única por (sede, lote) | **APROBADO** (2026-12-08) |

### 8.2 Alternativas consideradas

- **PN-01.A:**
  - impedir el bloqueo mientras haya reservas;
  - **cancelar automáticamente** (recomendada);
  - reasignar a otro lote;
  - dejar las reservas activas sin poder entregarse.
- **PN-01.B:**
  - vigente solo al crear;
  - **vigente al expirar la reserva** (recomendada);
  - vigente con un margen adicional de vida útil.
- **PN-01.C:**
  - solo la tarea periódica;
  - solo evaluación al leer;
  - **tarea periódica + comprobación en cada transición** (recomendada);
  - además, expiración oportunista en cada operación (mejora futura).
- **PN-01.E:** varias presentaciones por reserva; reserva en la propia sede;
  prórroga; sustitución de lote. Todas descartadas para el MVP por complejidad.
- **PN-02:**
  - roles en *custom claims* de Identity Platform o en **PostgreSQL**
    (recomendada);
  - operador de **una sede** (recomendada) o de varias;
  - administrador **global** (recomendada) o por sede.
- **PN-03:**
  - mínimo global o **por sede y presentación** (recomendada);
  - comparar con la existencia física o con la **disponible** (recomendada);
  - revisión diaria, horaria, por eventos o **eventos + conciliación**
    (recomendada).
- **PN-04:** FEFO automático, selección manual o FEFO con anulación manual.
  Se recomienda **FEFO en reservas y sugerencia en salidas**.
- **PN-05:**
  - **entero por presentación** (recomendada);
  - entero por unidad mínima;
  - decimal.
- **PN-06:**
  - **vencido desde el inicio del día** (recomendada);
  - vencido desde el día siguiente.

  Para etiquetas con solo mes y año no se propone ninguna regla automática.
- **PN-07:**
  - **lote global por (presentación, fabricante, número)** (recomendada);
  - lote por (presentación, número);
  - lote independiente por sede.
- **PN-08:**
  - **sobre el ajuste negativo con unidades reservadas:** rechazarlo y exigir
    cancelación previa;
  - **ajuste con liberación explícita y atómica** (recomendada);
  - cancelación automática elegida por el sistema;
  - **sobre la aprobación:** flujo de aprobación (descartado para el MVP).
- **PN-09:**
  - no modelar los indicadores;
  - indicadores solo informativos;
  - **indicadores + exclusión de control especial** (recomendada);
  - reglas obligatorias completas.
- **PT-02:**
  - **`FOR UPDATE` en orden determinista** (recomendada);
  - `UPDATE` condicional atómico (bueno para un lote, complejo para varios);
  - `SERIALIZABLE` con reintentos;
  - bloqueo optimista por versión.

### 8.3 Otras decisiones pendientes (sin recomendación en esta revisión)

| ID | Decisión | Bloquea modelo |
|---|---|---|
| PN-10 | Canal de alertas: solo en la aplicación o también por correo | **APROBADO 2026-12-10** (§8.20): solo en la aplicación |
| PN-11 | Retención de la trazabilidad y si se auditan también las consultas | **APROBADO 2026-12-10** (§8.21): conservación durante todo el MVP, sin eliminaciones automáticas; las consultas ordinarias no se auditan |
| PN-12 | Validar las exclusiones sugeridas (sección 5) y los supuestos (sección 9) | No |
| PT-01 | Versión de Python y si se versiona `.python-version` | No (sí antes de codificar) |
| PT-03 | Ejecución del publicador del outbox y del consumidor de alertas (necesario si se aprueba PN-03) | **APROBADO 2026-12-10** (§8.20) |
| PT-04 | Autenticación de GitHub Actions en GCP y número de ambientes | No |
| PT-05 | Infraestructura como código | No |
| PT-06 | Estructura de `docs/` para los seis apartados académicos | No |
| PT-07 | Herramientas auxiliares (`pytest`, `ruff`, `mypy`, Docker Compose, Conventional Commits) | No |
| PT-08 | Autenticación en desarrollo local | No |
| PT-09 | Disparo y aprobación del despliegue | No |

### 8.4 Estado frente al modelo relacional definitivo

- **Resueltas (aprobadas el 2026-12-08):** todas las decisiones que bloqueaban
  el modelo (PN-01.A a PN-01.E, PN-02, PN-03, PN-05, PN-07, PN-08, PN-09 y
  PT-02), además de las reglas de comportamiento PN-01.B, PN-04 y PN-06.
- **PN-11** (retención de la trazabilidad y auditoría de consultas) quedó
  aprobada el 2026-12-10 (§8.21).
- Los parámetros de la sección 8.5 no cambian la estructura, pero deben estar
  definidos antes de implementar las funciones que los usan.

### 8.5 Parámetros y subdecisiones pendientes de valor

| ID | Pendiente | Origen | Necesario antes de |
|---|---|---|---|
| PN-03.P1 | Días de anticipación del aviso de vencimiento | PN-03 | **APROBADO 2026-12-10** (§8.20): 30 días |
| PN-03.P2 | Frecuencia de la conciliación (propuesta: diaria) | PN-03 | **APROBADO 2026-12-10** (§8.20): diaria |
| PN-01.C.P1 | Intervalo de la tarea de expiración (propuesta: 5 minutos) | PN-01.C | Implementar reservas (fase 2) |
| PN-02.P1 | Permisos por operación que PN-02 no define: ¿quién bloquea y quién desbloquea lotes?, ¿quién administra el catálogo? (Umbrales de stock mínimo: **APROBADO 2026-12-10**, solo el administrador global, §8.20) | PN-02 | Implementar la autorización (fase 3); no cambia la estructura |
| PN-06.P1 | Zona horaria de la cadena | PN-06 | **APROBADO 2026-12-10** (§8.20): `America/Bogota` |
| PN-06.P2 | Responsable de fijar la fecha cuando la etiqueta solo indica mes y año (procedimiento fuera del sistema) | PN-06 | Operación real; no bloquea el desarrollo |
| PN-09.P1 | ¿Se operan en el MVP los medicamentos de **venta bajo fórmula** (con verificación física fuera del sistema) o se excluyen? La parte de **cadena de frío** quedó aprobada (sección 8.7) | PN-09 | Cargar el catálogo y validar las operaciones |

### 8.6 Propuestas registradas tras la auditoría de la fase 1 [PROPUESTA]

Ninguna de estas propuestas está aprobada ni es una regla vigente. Requieren
confirmación del equipo antes de tratarse como definitivas. (La propuesta
PN-08.P1 sobre ajustes se aprobó; ver la sección 8.7.)

| ID | Propuesta | Estado actual del código |
|---|---|---|
| PN-02.P1 | Operadores autorizados para **bloquear** lotes de su propia sede; administradores para **desbloquear** y para gestionar catálogo y umbrales | Bloqueo, desbloqueo y catálogo están restringidos provisionalmente al administrador |
| PN-06.P1 | Zona horaria de la cadena: `America/Bogota` | **APROBADO 2026-12-10** (§8.20); valor por defecto de `CHAIN_TIMEZONE` |
| PN-03.P1 | Avisos de vencimiento con **30 días** de anticipación | **APROBADO 2026-12-10** (§8.20); implementado |
| PN-03.P2 | Conciliación **diaria** | **APROBADO 2026-12-10** (§8.20); programación documentada en `docs/fase4-eventos-despliegue.md` |
| PN-01.C.P1 | Revisión de expiraciones **cada 5 minutos** | Existe el servicio de expiración y un comando manual (`python -m scripts.expirar_reservas`, fase 2); su programación con Cloud Scheduler no está implementada |

### 8.7 Reglas de cierre de la fase 1 [APROBADO 2026-12-08]

| ID | Regla aprobada | Implementación |
|---|---|---|
| PN-13 | **Presentaciones inactivas.** No se venden ni se entregan mediante una reserva. Una presentación con reservas `ACTIVA` no se desactiva hasta que se resuelvan. Desactivar no elimina existencias, movimientos ni historial | Servicio `desactivar_presentacion`: bloquea la presentación (`FOR UPDATE`) y rechaza la operación si hay reservas activas. La creación de reservas toma `FOR SHARE` sobre la presentación **antes** de las existencias, sin alterar el orden existencias → reservas de PT-02. La entrega rechaza presentaciones inactivas. No hay endpoint: los permisos de catálogo siguen pendientes (PN-02.P1) y el servicio queda restringido al administrador |
| PN-08.P1 | **Ajustes negativos** sobre existencias no vendibles (lote vencido o bloqueado, presentación inactiva), con motivo obligatorio y auditoría. Nunca cantidades negativas. Si afectan unidades reservadas, se usa el ajuste con liberación de PN-08. No habilitan ventas ni reservas | Los ajustes **positivos** sobre esas existencias se rechazan. Control especial sigue excluido de todo ajuste (PN-09) |
| PN-09.P1 (cadena de frío) | Las presentaciones con **cadena de frío** quedan excluidas de ventas comerciales y de nuevas reservas. Sus existencias siguen visibles en las consultas administrativas, con `disponible_para_venta` = 0. Disponibilidad y FEFO respetan la exclusión. No se implementan controles de temperatura ni se afirma cumplimiento farmacéutico | Regla única `es_vendible` (activa, sin control especial, sin cadena de frío), compartida por salidas, reservas, inventario, disponibilidad y FEFO. No requirió migración: el indicador `cadena_frio` existe desde `0001` |

Puntos que estas reglas no definen (pendientes, no se asumen):

- Entrega de una reserva existente si la presentación pasa a tener cadena de
  frío después de crearla. Hoy no hay operación que cambie ese indicador.
- Entradas y ajustes positivos de presentaciones con cadena de frío: hoy se
  permiten (inventario administrativo).
- Endpoint para desactivar y reactivar presentaciones (depende de PN-02.P1).

### 8.8 Decisiones de la API de reservas, fase 2 [APROBADO 2026-12-09]

Aprobadas por el equipo tras la auditoría técnica de la fase 2. Complementan
PN-01, PN-01.D y PN-02 sin modificarlas.

| ID | Decisión aprobada | Implementación |
|---|---|---|
| D1 | **Consulta de una reserva:** el administrador global y los operadores de la sede solicitante o de recogida. Un operador de una tercera sede no la consulta. Autorización en el backend | `GET /reservas/{id}`; regla `exigir_lectura_reserva`. La tercera sede recibe 403 sin datos de la reserva |
| D2 | **Creación:** solo un operador de la sede solicitante (su propia sede), sobre otra sede de recogida. **El administrador no crea reservas** | Se aplica en el servicio `crear_reserva` (también fuera de la capa HTTP) con `exigir_operador_solicitante` |
| D3 | **Entrega y cancelación:** sin cambios. Entrega: operador de la sede de recogida. Cancelación: operador de la sede solicitante o de recogida. Sin excepciones administrativas | `POST /reservas/{id}/entrega` y `/cancelacion`. El 403 no revela las sedes de la reserva |
| D4 | **Reserva vencida en la consulta:** se muestran creación, expiración, estado persistido y el indicador calculado `vencida` (reloj de PostgreSQL). Una reserva puede estar `ACTIVA` con `vencida=true` mientras no se procese su expiración. El GET nunca cambia el estado ni libera existencias | Campo `vencida` = hora de la BD ≥ `expira_en`. Es distinto del estado `EXPIRADA` |
| D5 | **Búsqueda por código:** el operador localiza la reserva con el código del cliente, con exactamente los permisos de D1 | `GET /reservas/codigo/{codigo}` (sin distinguir mayúsculas) |

Expiración en la fase 2: existe un comando manual, `python -m scripts.expirar_reservas`,
que solo informa salvo que se use `--confirmar`. Reutiliza el servicio de
expiración (PN-01.C). **La ejecución periódica automática sigue pendiente**
(PN-01.C.P1 y Cloud Scheduler). Hasta entonces, una reserva vencida permanece
`ACTIVA`, con sus unidades apartadas, hasta que se ejecute el comando o una
transición autorizada (entrega o cancelación) la expire.

Siguen **pendientes** y no se asumen:
- PN-01.C.P1: intervalo de la tarea de expiración y su programación en Cloud
  Scheduler.
- La autenticación real (Identity Platform, fase 3); hoy se usa la cabecera de
  desarrollo `X-Usuario-Uid`.
- Los puntos abiertos de §8.7 y los parámetros de §8.5.

### 8.9 Lectura de información por sede, fase 3 (C1) [APROBADO 2026-12-10]

Corrige el acceso de un operador a la información administrativa de otras
sedes. Complementa PN-02 y no modifica PN-01 ni D1–D5.

| Información | Administrador | Operador | Implementación |
|---|---|---|---|
| Disponibilidad comercial entre sedes (RF5): `GET /disponibilidad` | Todas las sedes | Las tres sedes | Sin cambios |
| Inventario detallado por lote: `GET /sedes/{id}/inventario` | Todas las sedes | Solo su sede | `exigir_lectura_sede` en `consultas.inventario_sede` |
| Movimientos: `GET /sedes/{id}/movimientos` | Todas las sedes | Solo su sede | `exigir_lectura_sede` en `inventario.listar_movimientos` |
| Sugerencia FEFO: `GET /sedes/{id}/sugerencia-fefo` | Todas las sedes | Solo su sede | `exigir_lectura_sede` en `consultas.sugerencia_fefo` |

- La regla se aplica en los servicios (también fuera de la capa HTTP).
- La autorización se evalúa **antes** de comprobar que la sede exista: un
  operador recibe 403 tanto para una sede ajena como para una inexistente; el
  403 no incluye datos de la otra sede. El administrador recibe 404 si la sede
  no existe.
- Las consultas de reservas siguen las reglas D1 y D5 sin cambios.

Puntos que C1 no define (pendientes, no se asumen):
- Si los campos agregados por sede de `GET /disponibilidad`
  (`cantidad_fisica`, `cantidad_reservada`, `unidades_vencidas`,
  `unidades_bloqueadas`) forman parte de la disponibilidad comercial o deben
  reservarse a la propia sede.
- Si las `asignaciones` (lote y existencia de la sede de recogida) de una
  reserva deben ocultarse al operador de la sede solicitante (D1).

### 8.10 Configuración segura de la autenticación, fase 3 (C2)

Desarrolla la decisión aprobada de que `AUTH_MODE=dev` solo existe en desarrollo
local aislado y en pruebas, nunca en GCP. Implementación en `app/core/config.py`
y `app/main.py`:

| Regla | Comportamiento |
|---|---|
| Modos | `AUTH_MODE` admite `dev` e `identity_platform` |
| `dev` | Solo con `ENVIRONMENT=local` o `test`. Se rechaza al cargar la configuración con `ENVIRONMENT=cloud` o si existe cualquier variable de Cloud Run: `K_SERVICE`, `K_REVISION`, `K_CONFIGURATION` (servicios) o `CLOUD_RUN_JOB`, `CLOUD_RUN_EXECUTION`, `CLOUD_RUN_TASK_INDEX`, `CLOUD_RUN_TASK_ATTEMPT`, `CLOUD_RUN_TASK_COUNT` (jobs), aunque esté vacía |
| `identity_platform` | Exige `GCP_PROJECT_ID` con formato de ID de proyecto de GCP, sin valor por defecto. Los proyectos `demo-*` del emulador se rechazan en un entorno cloud |
| Emulador | `FIREBASE_AUTH_EMULATOR_HOST` (configuración o variable del proceso) se rechaza en un entorno cloud |
| Arranque | Sin un verificador de ID tokens inyectado (§8.11), `create_app` se niega a iniciar la API con `AUTH_MODE=identity_platform` |
| Cabecera de desarrollo | `X-Usuario-Uid` solo identifica en modo `dev`; en cualquier otro modo toda petición responde 401 |

Entorno cloud significa `ENVIRONMENT=cloud` o la presencia de variables de
Cloud Run. Los scripts (por ejemplo, `scripts.expirar_reservas`) no crean la
API y no usan la cabecera de desarrollo, por lo que pueden cargar la
configuración `identity_platform`.

### 8.11 Adaptador de autenticación Bearer, fase 3 (C3)

Implementación en `app/core/seguridad.py`, `app/api/deps.py` y `app/main.py`.
Detalle técnico y guía para C4: `docs/fase3-autenticacion.md`.

| Regla | Comportamiento |
|---|---|
| Modo `dev` | Sin cambios: `X-Usuario-Uid` (solo local y pruebas, §8.10). No admite verificador |
| Modo `identity_platform` | Un único `Authorization: Bearer <token>` → verificador → `usuario.activo`, rol y sede en PostgreSQL. `X-Usuario-Uid` se ignora siempre |
| Rechazos | 401 con `WWW-Authenticate: Bearer` (sin credenciales), `Bearer error="invalid_request"` (malformado, vacío o duplicado) o `Bearer error="invalid_token"` (rechazado por el verificador, uid desconocido, inactivo o sin rol). Mensaje genérico, sin token ni uid |
| Fallo interno del verificador | 503 `AUTENTICACION_NO_DISPONIBLE`, sin detalles; la excepción original se descarta |
| Inyección | Solo explícita: `create_app(settings, verificador=...)`. Ninguna variable de entorno elige el verificador |
| Simuladores | Solo en `tests/` (fuera de la imagen Docker), con `es_simulado = True`; `create_app` los rechaza salvo con `ENVIRONMENT=test` fuera de Cloud Run |
| Arranque | Sin verificador, `identity_platform` no arranca. Hasta C4 no existe verificador real, por lo que ninguna instancia cloud puede iniciarse en este modo |
| Limitación (C4) | `es_simulado = False` es una declaración, no una prueba criptográfica. Resuelta en C4 (§8.12): solo se acepta la clase real concreta |

Autorización por rol y sede (PN-02, C1) y reglas de reservas (D1–D5) sin
cambios: el actor resuelto es el mismo en ambos modos.

### 8.12 Verificador real de Identity Platform, fase 3 (C4)

Implementación en `app/core/identity_platform.py` y `app/main.py`; detalle en
`docs/fase3-autenticacion.md`. **La aplicación aún no está lista para
producción**: MFA (C5, §8.13), sesiones (C6, §8.14), auditoría (C7, §8.15) y administración de identidades (C9, §8.17) ya están implementados; faltan la verificación con Identity Platform real y el despliegue (C10, §8.18).

| Regla | Comportamiento |
|---|---|
| Verificación | `firebase_admin.auth.verify_id_token()` (`firebase-admin` 7.8.0): firma RS256 con los certificados de Google, `kid`, `alg`, `aud`, `iss`, `sub`, `iat`, `exp`. Además `auth_time` presente y no futuro, y sin tenant. Tolerancia de reloj: 5 s |
| Credenciales | Application Default Credentials y `GCP_PROJECT_ID` explícito; sin archivos de clave. Sin ADC o sin proyecto, la API no arranca |
| Selección | En `identity_platform`, `create_app` construye el verificador real. Solo acepta inyectar esa clase exacta; los simuladores, solo con `ENVIRONMENT=test` fuera de Cloud Run; cualquier otro objeto se rechaza |
| Emulador | `FIREBASE_AUTH_EMULATOR_HOST` se rechaza con el verificador real en cualquier entorno, al arrancar y en cada petición (con él, el SDK acepta tokens sin firma) |
| Errores | Token inválido, vencido o de otro proyecto: 401. Certificados no disponibles u otro fallo del verificador: 503. Sin tokens ni mensajes del SDK en respuestas o registros |
| Revocación | `check_revoked=False` (provisional, sin llamada remota por petición). Se comprueba `usuario.activo` en PostgreSQL en cada petición; la revocación efectiva llega con C6 |
| Dependencias | `firebase-admin==7.8.0`; `httpx` de pruebas fijado en 0.28.1 por exigencia del SDK (aprobado 2026-12-10) |

### 8.13 MFA TOTP obligatorio, fase 3 (C5)

Desarrolla la decisión aprobada de MFA TOTP obligatorio para administradores y
operadores. Implementación en `app/core/seguridad.py` (`exigir_mfa_totp`) y
`app/api/deps.py`; detalle, incorporación de empleados y pendientes en
`docs/fase3-autenticacion.md` §6.

| Regla | Comportamiento |
|---|---|
| Alcance | Todos los endpoints protegidos (`obtener_actor`) en `AUTH_MODE=identity_platform`; todos los roles, sin excepciones |
| Evidencia | Solo `firebase.sign_in_second_factor == "totp"` del ID token verificado; igualdad exacta, sin normalizar |
| Orden | Token inválido o ausente → 401; token válido sin TOTP → 403 `MFA_REQUERIDO` **antes** de consultar PostgreSQL; después, usuario activo, rol y sede (sin cambios) |
| Cliente | Encabezados, parámetros o cuerpos que declaren MFA se ignoran |
| Sin cambios | Modo `dev` (sin MFA, solo local y pruebas), endpoints públicos, PN-02, C1 y D1–D5 |
| Fuera del backend | Inscripción y desafío TOTP con Firebase JavaScript SDK (fase 5); FastAPI no genera ni verifica códigos TOTP |
| Pendiente | Comprobar con Identity Platform real la renovación de tokens y el primer acceso tras la inscripción; procedimiento de recuperación de MFA (C9) |

### 8.14 Sesiones de servidor revocables, fase 3 (C6)

Desarrolla la decisión aprobada de sesiones independientes y revocables con
inactividad máxima de 15 minutos. Detalle en `docs/fase3-autenticacion.md` §7.

| Regla | Comportamiento |
|---|---|
| Creación | `POST /sesiones` con Bearer: ID token verificado (`check_revoked=True`), MFA TOTP y `auth_time` ≤ 5 minutos; usuario activo con rol |
| Uso | Endpoints protegidos solo con la cookie de sesión; el Bearer no los autentica |
| Vigencia | Inactividad ≤ 15 minutos (APROBADO) y duración máxima de 12 horas **[PROVISIONAL]**, con el reloj de PostgreSQL; sin renovación de sesiones vencidas |
| Almacenamiento | Tabla `sesion` (migración `0002`); identificador y token CSRF solo como SHA-256; la BD exige `segundo_factor = 'totp'` |
| Cookies | `__Host-`, `Secure`, `HttpOnly` (la de sesión), `SameSite=Strict` |
| CSRF | `X-CSRF-Token` obligatorio en métodos no seguros (403 `CSRF_INVALIDO`) |
| Revocación | Sesión actual, una sesión propia o todas; la de otros usuarios queda para C9 |
| Sin cambios | Modo `dev`, PN-02, C1 y D1–D5 |

### 8.15 Auditoría de seguridad, fase 3 (C7)

Reutiliza `operacion_auditoria` (inmutable). Detalle en
`docs/fase3-autenticacion.md` §8.

| Regla | Comportamiento |
|---|---|
| Eventos | Creación, cierre y revocación de sesiones; rechazos de inicio de sesión con identidad verificada (MFA, autenticación no reciente, usuario no habilitado); CSRF rechazado; escrituras denegadas por autorización |
| Secretos | Nunca tokens, cookies, CSRF, contraseñas ni secretos TOTP; `auditar` rechaza esas claves |
| Fallos | Éxitos en la misma transacción (sin auditoría no hay operación); rechazos en transacción propia sin alterar la respuesta |
| Fuera de alcance | Auditoría individual de las consultas ordinarias de inventario (PN-11, APROBADO 2026-12-10, establece únicamente que no se auditan); consulta de la auditoría por API |
| Pendiente | Auditoría de **lecturas denegadas**: cuestión independiente de PN-11, **todavía no decidida** (ni aprobada ni prohibida). Hoy solo se auditan las escrituras denegadas |
| Retención | Conservación de `operacion_auditoria` durante todo el MVP, sin eliminaciones automáticas (PN-11, §8.21) |

### 8.16 Superficie pública y OpenAPI, fase 3 (C8)

Detalle en `docs/fase3-autenticacion.md` §9.

| Regla | Comportamiento |
|---|---|
| Rutas públicas | `GET /salud`, `GET /docs`, `GET /openapi.json` y `POST /sesiones` (exige Bearer); `/redoc` y `/docs/oauth2-redirect` desactivadas |
| Rutas protegidas | Todas las demás dependen de `obtener_actor`; comprobado automáticamente sobre todo el documento OpenAPI |
| OpenAPI | Esquemas Bearer, cookie de sesión y CSRF; 401 y 403 en toda ruta protegida; 503 en `POST /sesiones`; sin información sensible |
| Pendiente | Decidir si `/docs` y `/openapi.json` siguen públicos en producción |
| Fase 5 (F5-1) | Los archivos estáticos del frontend en `/app/` son públicos, solo de lectura y sin datos. `GET /yo` está protegido (§8.22) |
| Fase 5 (F5-2) | `GET /configuracion-frontend` es pública (configuración web de Firebase, sin secretos; solo con identity_platform) |

### 8.17 Administración privada de identidades, fase 3 (C9)

Detalle en `docs/fase3-autenticacion.md` §10.

| Regla | Comportamiento |
|---|---|
| Arquitectura | Servicio Cloud Run privado (`app.admin.main:create_admin_app`), invocado solo por el servicio público con ID token de Google (`roles/run.invoker`, `X-Serverless-Authorization`) |
| Autorización | El privado revalida la sesión C6, el CSRF y que el empleado sea administrador global activo; no confía en el servicio público |
| Operaciones | Alta, cambio de rol y sede, activación, desactivación y recuperación de TOTP; con auditoría y revocación de sesiones |
| Invariantes | Siempre un administrador activo; nadie se desactiva ni recupera su propio TOTP; sin correos ni MFA en PostgreSQL |
| MFA | La recuperación nunca concede acceso sin TOTP; el SDK de Python no gestiona MFA: se usa la API REST de Identity Toolkit **[POR VERIFICAR]** |
| Último administrador | Procedimiento manual de emergencia con dos personas, fuera de la aplicación |

### 8.18 IAM, roles de base de datos y despliegue, fase 3 (C10)

Detalle en `docs/fase3-iam-despliegue.md`. Preparación documental y de código;
**ningún recurso de GCP creado**.

| Regla | Comportamiento |
|---|---|
| Cuentas de servicio | Una por componente, sin claves JSON |
| `firebaseauth.users.get` | `sa-api-publica` (revocación al crear sesiones) y `sa-admin-identidades` |
| Gestión de cuentas | `users.create`, `users.update` y `users.delete` solo para `sa-admin-identidades` |
| Servicio privado | `--no-allow-unauthenticated`; `roles/run.invoker` solo para `sa-api-publica` |
| Base de datos | `scripts/sql/roles_produccion.sql`: sin DELETE, TRUNCATE ni DDL; auditoría solo SELECT e INSERT; probado ejecutando ambos servicios con esos roles |
| Pendiente | Verificación en GCP real, ingress interno del servicio privado y retención de respaldos de Cloud SQL (no forma parte de PN-11). La retención de la auditoría está decidida (PN-11, §8.21) |
### 8.19 Eventos y alertas, fase 4

| Bloque | Regla | Estado |
|---|---|---|
| F4-1 | La alerta de stock mínimo se abre si **disponible vendible ≤ mínimo** y se cierra si disponible > mínimo o si se elimina el umbral | **APROBADO** (2026-12-10, responsable del proyecto) |
| F4-1 | Disponible vendible por sede (`app/services/alertas.py`): excluye vencidos, bloqueados, reservados y presentaciones no vendibles (misma definición que `GET /disponibilidad`); sin fila en `stock_minimo` no hay umbral ni alerta | Implementado |
| F4-1 | Evaluación idempotente por (sede, presentación), serializada con un bloqueo de aviso; nunca modifica inventario ni reservas | Implementado |
| F4-2 | Publicador del outbox (`app/services/publicador_outbox.py`) con adaptador inyectable: entrega **al menos una vez** (marca publicado solo tras la confirmación del transporte; un fallo posterior produce un duplicado, nunca una pérdida), `FOR UPDATE SKIP LOCKED` para instancias concurrentes, reintentos sin límite con espera exponencial acotada (30 s a 1 h) y sin orden global garantizado. Migración `0004` (columnas nuevas) | Implementado; transporte y ejecución pendientes de PT-03 |
| F4-2 | Rol de BD `stockalert_publicador`: solo lee el outbox y actualiza sus columnas de estado | Implementado (`scripts/sql/roles_produccion.sql`) |
| F4-3 | Consumidor independiente del transporte (`app/services/consumidor_eventos.py`): reevalúa el stock mínimo de los pares (sede, presentación) afectados por `INVENTARIO_ACTUALIZADO`, `RESERVA_*` y `LOTE_BLOQUEADO`/`LOTE_DESBLOQUEADO` | Implementado |
| F4-3 | Idempotencia: el id del evento se registra en `evento_procesado` (migración `0005`) en la misma transacción que su efecto; duplicados y copias concurrentes no repiten nada; un fallo deshace también el registro y permite el reintento. Tipos no admitidos: `IGNORADO`. Mensajes mal formados: `EventoInvalido` (no reintentar) | Implementado |
| F4-3 | El desbloqueo de un lote emite `LOTE_DESBLOQUEADO` (antes no dejaba evento, contra PN-03) | Implementado |
| F4-3 | Rol de BD `stockalert_consumidor`: lee inventario y umbrales; solo escribe `alerta` y `evento_procesado` | Implementado |
| F4-4 | Alerta de vencimiento por existencia (sede, lote): abierta mientras haya unidades **físicas** (incluidas bloqueadas y reservadas) y `vencimiento − hoy ≤ ALERTA_VENCIMIENTO_DIAS` con el reloj de la BD (incluye lotes ya vencidos, PN-06); se cierra al quedar sin unidades físicas en la sede | **APROBADO 2026-12-10**; implementado |
| F4-4 | **Cierre por corrección de fecha:** la alerta también se cierra cuando una corrección válida de la fecha de vencimiento (PN-07, `CORREGIR_VENCIMIENTO_LOTE`, solo administrador y auditada) sitúa el lote fuera de la ventana de 30 días. La alerta no se borra: queda `CERRADA` con el detalle del cierre (historial conservado). La corrección no emite evento: el cierre ocurre en la siguiente conciliación diaria | **APROBADO 2026-12-10**; implementado y probado |
| F4-4 | `ALERTA_VENCIMIENTO_DIAS` = 30 por defecto (PN-03.P1 aprobado) | Implementado |
| F4-4 | Conciliación (`app/services/conciliacion.py`, `python -m scripts.conciliar_alertas`): recorre umbrales, existencias y alertas abiertas sin depender de eventos; una transacción por objeto; segura en paralelo. Ejecución diaria (PN-03.P2 aprobado). Usa el rol `stockalert_consumidor` | Implementado |
| F4-5 | `GET /sedes/{id}/alertas` (filtros `estado`, `tipo`, `limite`) y `GET /sedes/{id}/umbrales`: administrador y operadores de esa sede (misma regla que C1) | Implementado |
| F4-5 | `PUT /sedes/{id}/umbrales/{presentacion}`: solo el administrador global (PN-02.P1 aprobado para umbrales); reevalúa la alerta en la misma transacción y se audita (`UMBRAL_STOCK_MINIMO_FIJADO`) | Implementado |
| F4-5 | Sin cierre manual de alertas (no hay regla aprobada) ni eliminación de umbrales (el rol de BD no tiene DELETE); sin correo (PN-10 aprobado: solo en la aplicación) | Decisión de implementación |
| F4-6 | Adaptadores Pub/Sub (`app/eventos/pubsub.py`): publicación por la API REST con ADC y traducción de mensajes push a códigos HTTP; diseño de Cloud Run, IAM/OIDC, Scheduler, reintentos, mensajes fallidos, retención y costes en `docs/fase4-eventos-despliegue.md` | Preparado, sin desplegar |
| PN-11 | `outbox_evento`, `evento_procesado` y `alerta` (incluidas las cerradas) se conservan durante todo el MVP; sin eliminaciones automáticas (§8.21) | **APROBADO 2026-12-10** |
| Nota | Los cambios de catálogo no emiten eventos: los cubre la conciliación diaria | Implementado |

### 8.20 Decisiones de la fase 4 [APROBADO 2026-12-10]

| ID | Decisión |
|---|---|
| PN-03.P1 | Alertas de vencimiento desde **30 días** antes (`ALERTA_VENCIMIENTO_DIAS=30`) |
| PN-03.P2 | Conciliación **diaria** (Cloud Scheduler) |
| PN-10 | Alertas **solo dentro de StockAlert Cloud** en el MVP; sin correo |
| PN-02.P1 (parcial) | Solo el **administrador global** modifica umbrales de stock mínimo. Bloqueo, desbloqueo y catálogo siguen pendientes (restricción provisional al administrador) |
| PN-06.P1 | Zona horaria oficial **America/Bogota** |
| PT-03 | Publicador: **Cloud Run Job** programado **cada 5 minutos** con Cloud Scheduler. Consumidor: **Cloud Run privado** con **Pub/Sub push autenticado** (OIDC + IAM) |
| Vencimiento | Por (sede, lote); cuenta toda existencia **física** (disponible, bloqueada y reservada); alerta abierta si quedan unidades y el vencimiento está dentro de 30 días o ya pasó; se cierra cuando el lote no tiene unidades físicas en esa sede; fechas en la zona aprobada |
| Stock mínimo | Sin cambios: alerta cuando disponible vendible ≤ umbral |
| Corrección de fecha | Una corrección auditada (PN-07) que sitúe el lote fuera de la ventana de 30 días cierra su alerta en la siguiente conciliación diaria, conservando el historial |

### 8.21 Retención de la trazabilidad y auditoría de consultas (PN-11) [APROBADO 2026-12-10]

| Regla | Decisión |
|---|---|
| Conservación | Durante **todo el MVP** se conservan todos los registros de `outbox_evento`, `evento_procesado`, `alerta` (abiertas y cerradas) y `operacion_auditoria` |
| Eliminaciones | **Ninguna eliminación automática** (ni purgas programadas ni tareas de limpieza). Los roles de la aplicación siguen sin `DELETE` ni `TRUNCATE` |
| Consultas | Las consultas ordinarias de inventario **no se auditan individualmente** |
| Auditoría vigente | Se mantiene la auditoría de negocio y de seguridad ya implementada (§8.15, §8.17 y fase 4), sin cambios |
| Seguimiento | **Revisión mensual** del crecimiento de esas tablas y del almacenamiento de PostgreSQL (Cloud SQL) |
| Infraestructura | Durante el MVP no se incorporan recursos adicionales ni procesos de archivado o purga para la retención. No impide optimizaciones futuras de PostgreSQL |

**No forman parte de PN-11 y siguen PENDIENTES:**
- los parámetros de Pub/Sub: `retryPolicy`, `maxDeliveryAttempts`, plazo de confirmación y retención de mensajes en temas y suscripciones;
- la retención de los respaldos de Cloud SQL: días de backups automáticos y de recuperación a un punto en el tiempo, y exportaciones.

### 8.22 Frontend base, fase 5 (F5-1)

Detalle en `docs/fase5-frontend.md`.

| Regla | Comportamiento |
|---|---|
| Tecnología | HTML5, CSS3 y JavaScript con ES Modules, sin frameworks de frontend (**confirmado**) |
| Servicio | Servicio público, en `/app/`, desde `app/static/` (mismo origen). Navegación por hash |
| `GET /yo` | Protegido con `obtener_actor`. Devuelve solo `usuario_id`, `uid`, `rol` y `sede_id`. El frontend solo oculta opciones |
| Seguridad | Cabeceras de seguridad y CSP restrictiva en todas las respuestas. `/docs` con una CSP propia por hash. Sin almacenamiento de tokens en el navegador |
| F5-2 (autorizado 2026-12-10) | SDK web de Firebase **13.5.0** (módulos oficiales para navegador, verificados y copiados en el repositorio, redirigidos por un import map autorizado por hash); `inMemoryPersistence`; `connect-src` solo hacia `identitytoolkit` y `securetoken`; **`GET /configuracion-frontend` pública** (`api_key`, `auth_domain` y `project_id`, solo con identity_platform); acceso con correo y contraseña, inscripción inicial y desafío TOTP; `POST /sesiones` solo tras el TOTP; cierre de sesión con CSRF; navegación por rol según `GET /yo`. FastAPI sigue autorizando todo |
| Pendiente | Verificación con Identity Platform real (flujo TOTP de extremo a extremo, reCAPTCHA desactivado, clave restringida por dominio) y validación visual en varios navegadores |
| F5-3 | Catálogo (crear solo el administrador), inventario por sede y lote, movimientos (entradas, salidas con sugerencia FEFO y ajustes PN-08) con `Idempotency-Key` por operación lógica, y bloqueo y desbloqueo (solo el administrador). Solo usa la API existente, sin cambios de reglas ni permisos |
| F5-4 | Disponibilidad y reservas: crear (operador, otra sede), buscar por código o ID, entregar y cancelar con `Idempotency-Key`. **Nuevo `GET /reservas` de solo lectura** con permisos D1, filtros y límite (autorizado) |
| F5-5 | Alertas de stock mínimo y vencimiento por sede con filtros, y umbrales (fijarlos solo el administrador). Sin cierre manual ni otros canales (PN-10) |
| F5-6 | Administración de empleados para el administrador global sobre el intermediario C9: rol y sede, activación, desactivación (con reintento si quedó sin sincronizar) y recuperación TOTP |
| F5-7 | Pruebas transversales (contratos, escrituras separadas de la recarga, navegación, accesibilidad estática, seguridad) y Chrome headless. Pendiente: validación con Identity Platform y GCP reales |
| Limitaciones F5-3 | No hay endpoint que liste los motivos de ajuste (se usa la lista PN-08, verificada contra la BD) ni reservas por sede (las reservas a cancelar se indican por identificador). PN-02.P1 sigue pendiente |

## 9. Supuestos (pendientes de validación, PN-12)

- Las tres sedes comparten catálogo y una única base de datos central
  (**confirmado**).
- Conectividad permanente a internet en las sedes.
- Volumen de datos moderado (miles de referencias).
- Presupuesto académico: se priorizan niveles gratuitos o mínimos de GCP.
