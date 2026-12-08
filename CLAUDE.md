# CLAUDE.md — StockAlert Cloud

Guía para Claude Code y para cualquier persona que contribuya al repositorio.
Proyecto académico de Maestría en Computación en la Nube: aplicación web para
administrar el inventario farmacéutico de **tres droguerías de una misma cadena**.

- Alcance, exclusiones, fases y registro de decisiones pendientes:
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
   una persona del equipo.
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
- Estrategia de bloqueo para reservas (PT-02).
- Forma de ejecutar el publicador del outbox (PT-03).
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

### Propuestas técnicas [PROPUESTA]
- Separación lógica de sedes mediante `sede_id` en las tablas de inventario.
- Movimientos **inmutables** (append-only): las correcciones se registran como un
  nuevo ajuste.
- Cada movimiento registra usuario, fecha y hora en UTC, sede, lote, cantidad,
  tipo, motivo y un identificador de correlación.
- Idempotencia mediante la cabecera `Idempotency-Key` en las operaciones que
  modifican stock.
- Consumidores de Pub/Sub idempotentes (entrega *at-least-once*).
- Job de alertas disparado por Cloud Scheduler, independiente de la actividad de
  los usuarios.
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

### Pendientes; no asumir [PENDIENTE]
- **Ciclo de vida de la reserva**: estados, expiración, efecto de confirmarla,
  quién la crea o aprueba, y por tanto la fórmula de "cantidad disponible"
  (PN-01).
- **Criterio de asignación de lotes** (FEFO u otro) (PN-04).
- **Unidad de cantidad** y si se permite fraccionar (PN-05).
- **Regla exacta de vencimiento**: día de corte y zona horaria (PN-06).
- **Identidad y unicidad del lote** (PN-07).
- **Mecanismo de bloqueo**: `SELECT … FOR UPDATE`, actualización condicional
  atómica u otro (PT-02).

## 5. Seguridad [APROBADO salvo indicación]

- **Identity Platform autentica; la API autoriza** mediante roles (`administrador`,
  `operador`) y **permisos por sede**. La API valida el token en cada petición.
- **No almacenar contraseñas** (ni sus hashes) de empleados en PostgreSQL.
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
- **Permisos específicos de cada rol [PENDIENTE, PN-02]**: si un operador puede
  tener varias sedes, si el administrador es global o por sede, quién hace ajustes
  o desbloquea lotes, y el alcance de la consulta a otras sedes.

## 6. Pruebas

### Aprobado [APROBADO]
- Las operaciones de riesgo (reservas, salidas, ajustes) deben tener pruebas de:
  - **Concurrencia**: solicitudes simultáneas sobre el mismo inventario no pueden
    sobreasignar ni dejar cantidades disponibles negativas.
  - **Idempotencia**: repetir la misma operación no duplica su efecto.
- Pruebas de las reglas: lote vencido, lote bloqueado, cantidad insuficiente,
  sede no autorizada.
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

No implementar: **inteligencia artificial, facturación, historias clínicas ni
transferencias logísticas complejas**. Otras exclusiones sugeridas, aún por
validar, están en [docs/01-alcance.md](docs/01-alcance.md).

## 9. Documentación académica [APROBADO]

El trabajo se documenta en seis apartados: **identificación, descripción del
proyecto, objetivos, ADR, stack tecnológico y diagrama/capas arquitectónicas**.
