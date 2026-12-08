# 01 — Alcance del proyecto

**Proyecto:** StockAlert Cloud
**Contexto:** Maestría en Computación en la Nube — proyecto académico
**Estado:** Borrador revisado (2026-12-08). Contiene requisitos confirmados y
propuestas pendientes de validación, marcadas en cada sección.

Convención:
- **Confirmado**: acordado por el equipo.
- **Propuesta**: sugerencia aún no validada.
- **PN-xx / PT-xx**: decisión pendiente, de negocio o técnica (sección 8).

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
- Los permisos concretos de cada rol están **pendientes** (PN-02).

## 3. Propuestas pendientes de validación

Ninguna de estas propuestas se implementa hasta que se apruebe.

| Tema | Propuesta | Decisión |
|---|---|---|
| Permisos del administrador | Gestiona catálogo, asignación de roles por sede, umbrales, ajustes y desbloqueo de lotes | PN-02 |
| Permisos del operador | Registra entradas y salidas de sus sedes, crea reservas, consulta otras sedes en solo lectura | PN-02 |
| Ciclo de vida de reservas | Estados con confirmación, cancelación y expiración | PN-01 |
| Asignación de lotes | FEFO (primero en vencer, primero en salir) | PN-04 |
| Cantidades | Enteros en la unidad mínima de la presentación | PN-05 |
| Alertas | Calculadas por un job periódico disparado por Cloud Scheduler | PN-03 |
| Movimientos | Inmutables; las correcciones se registran como ajustes | Técnica (CLAUDE.md) |

## 4. Requisitos no funcionales

**Confirmados**
- Consistencia transaccional en inventario y reservas (PostgreSQL).
- Seguridad: sin contraseñas en la base de datos y sin secretos en el
  repositorio; secretos en Secret Manager; accesos con IAM.
- Observabilidad con Cloud Logging y Cloud Monitoring.
- Versiones, pruebas y despliegue apoyados en GitHub y GitHub Actions.
- Pruebas de concurrencia e idempotencia en operaciones de riesgo.

**Propuestos**
- IAM con mínimo privilegio y una cuenta de servicio por componente.
- Logs estructurados con identificador de correlación.

## 5. Exclusiones

### Acordadas (fuera del MVP)
- Inteligencia artificial.
- Facturación.
- Historias clínicas.
- Transferencias logísticas complejas.

### Sugeridas, pendientes de validación (PN-12)
- Funciones clínicas o de pacientes en general (fórmulas médicas, datos de
  pacientes), como extensión de la exclusión de historias clínicas.
- Traslado físico de mercancía tras una reserva (rutas, transporte, seguimiento
  de envíos). Depende de PN-01.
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
| **4. Eventos y alertas** | Procesamiento asíncrono confiable | Outbox, publicador a Pub/Sub, alertas con Cloud Scheduler |
| **5. Frontend inicial** | Interfaz web | HTML/CSS/JS para inventario, movimientos, disponibilidad, reservas y alertas |
| **6. Nube y CI/CD** | Despliegue en GCP | Cloud Run, Cloud SQL, Secret Manager, IAM, GitHub Actions, Logging y Monitoring |
| **7. Cierre académico** | Evidencia y sustentación | Documento en seis apartados, diagramas, resultados de pruebas, demo |

- Cada fase se aprueba antes de iniciar la siguiente.
- La fase 1 no empieza hasta resolver las decisiones marcadas como bloqueantes
  en la sección 8.
- **Despliegue:** ningún despliegue en Cloud Run ni cambio en recursos de GCP se
  realiza sin autorización explícita del equipo, sea manual o mediante GitHub
  Actions. El mecanismo de disparo y aprobación está pendiente (PT-09).

## 7. Criterios de aceptación del MVP

1. Ninguna combinación de operaciones concurrentes produce cantidades disponibles
   negativas ni reservas por encima de lo disponible.
2. Un lote vencido o bloqueado nunca es reservable.
3. Cada cambio de inventario tiene un registro trazable asociado.
4. Un usuario no puede realizar operaciones en una sede para la que no tiene
   permiso.
5. Las alertas de stock mínimo y vencimiento se generan sin intervención manual.
6. No existe ningún secreto en el repositorio.
7. El pipeline de CI ejecuta las pruebas automáticamente. El despliegue en Cloud
   Run se realiza mediante el pipeline **solo tras autorización explícita**
   (PT-09).

## 8. Registro de decisiones pendientes

Columna **Bloquea BD**: indica si debe resolverse antes de diseñar la base de
datos.

### De negocio (las decide el equipo, no el asistente)
| ID | Decisión | Bloquea BD |
|---|---|---|
| PN-01 | Ciclo de vida de la reserva: estados, expiración, quién la crea o aprueba, qué ocurre al confirmarla (¿se descuenta en origen?, ¿entra en destino?) y cómo afecta a la cantidad disponible | Sí |
| PN-02 | Permisos por rol: ¿operador con una o varias sedes?, ¿administrador global o por sede?, ¿quién hace ajustes y desbloquea lotes?, ¿alcance de la consulta a otras sedes? | Sí |
| PN-03 | Stock mínimo y alertas: ¿dónde se define el mínimo (sede + presentación, global…)?, ¿con cuánta anticipación se alerta el vencimiento?, ¿quién recibe las alertas? ¿Con qué frecuencia se calculan? | Sí (nivel de definición) / No (frecuencia) |
| PN-04 | Criterio de asignación de lotes en salidas y reservas (FEFO, manual u otro) | Parcial |
| PN-05 | Unidad de cantidad y fraccionamiento (por ejemplo, tabletas sueltas de un blíster) | Sí |
| PN-06 | Regla de vencimiento: ¿vence al inicio o al final del día indicado?, ¿con qué zona horaria? | Parcial |
| PN-07 | Identidad del lote: ¿el número de lote es único por presentación, por laboratorio o global? | Sí |
| PN-08 | Ajustes: ¿motivo obligatorio de una lista cerrada?, ¿requieren aprobación? | Sí |
| PN-09 | Datos regulatorios necesarios (registro sanitario, cadena de frío, medicamentos de control especial), si aplican | Sí |
| PN-10 | Canal de alertas: solo en la aplicación o también por correo | No |
| PN-11 | Retención de la trazabilidad y si se auditan también las consultas | Parcial |
| PN-12 | Validar las exclusiones sugeridas (sección 5) y los supuestos (sección 9) | No |

### Técnicas (se resuelven con ADR cuando se autorice)
| ID | Decisión | Bloquea BD |
|---|---|---|
| PT-01 | Versión de Python y si se versiona `.python-version` | No (sí antes de codificar) |
| PT-02 | Estrategia de bloqueo para reservas (`SELECT … FOR UPDATE`, actualización condicional atómica u otra) | Sí |
| PT-03 | Ejecución del publicador del outbox (servicio aparte en Cloud Run o endpoint disparado por Cloud Scheduler) | No |
| PT-04 | Autenticación de GitHub Actions en GCP (Workload Identity Federation o llaves) y número de ambientes | No |
| PT-05 | Infraestructura como código (Terraform, scripts `gcloud` o configuración documentada) | No |
| PT-06 | Estructura de `docs/` para los seis apartados académicos | No |
| PT-07 | Herramientas auxiliares (`pytest`, `ruff`, `mypy`, Docker Compose, Conventional Commits) | No |
| PT-08 | Autenticación en desarrollo local (emulador de Firebase Auth, proyecto de pruebas de Identity Platform u otra) | No |
| PT-09 | Disparo y aprobación del despliegue (manual con aprobación o automático tras merge con revisión obligatoria) | No |

## 9. Supuestos (pendientes de validación, PN-12)

- Las tres sedes comparten catálogo y una única base de datos central
  (**confirmado**).
- Conectividad permanente a internet en las sedes.
- Volumen de datos moderado (miles de referencias).
- Presupuesto académico: se priorizan niveles gratuitos o mínimos de GCP.
