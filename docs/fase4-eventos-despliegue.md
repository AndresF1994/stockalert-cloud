# Fase 4 (F4-6) — Integración de eventos y alertas con GCP (preparación)

Documento de diseño. **No se ha creado, activado ni configurado ningún
recurso de GCP**, no se han generado credenciales y las pruebas no hacen
llamadas reales. Las decisiones marcadas **[PENDIENTE]** requieren aprobación.
Lo marcado **[POR VERIFICAR]** debe comprobarse en GCP real.

## 1. Componentes implementados (código, sin desplegar)

| Componente | Código | Estado |
|---|---|---|
| Evaluación de stock mínimo | `app/services/alertas.py` (F4-1) | Implementado |
| Publicador del outbox | `app/services/publicador_outbox.py` (F4-2) | Implementado; Job programado (PT-03) |
| Consumidor idempotente | `app/services/consumidor_eventos.py` (F4-3) | Implementado; Pub/Sub push (PT-03) |
| Vencimientos y conciliación | `app/services/conciliacion.py`, `scripts/conciliar_alertas.py` (F4-4) | Implementado (30 días y ejecución diaria, aprobados) |
| API de alertas y umbrales | `app/api/routers/alertas.py` (F4-5) | Implementado |
| Adaptadores Pub/Sub | `app/eventos/pubsub.py`: `PublicadorPubSub` (API REST `topics.publish`, ADC, sin dependencias nuevas) y `respuesta_push` (envoltura push → código HTTP) | Implementado |
| Consumidor push privado | `app/worker/main.py` (`create_worker_app`) | Implementado, sin desplegar |
| Job del publicador | `scripts/publicar_outbox.py` | Implementado, sin desplegar |

## 2. Diseño en Cloud Run (PT-03, APROBADO 2026-12-10)

| Componente | Despliegue | Punto de entrada |
|---|---|---|
| Publicador del outbox | **Cloud Run Job** `stockalert-publicador`, ejecutado **cada 5 minutos** por Cloud Scheduler | `python -m scripts.publicar_outbox`: lotes hasta vaciar o 240 s; salida 1 si hubo fallos (quedan pendientes), 2 si falta configuración |
| Consumidor | **Cloud Run privado** `stockalert-worker` (`--no-allow-unauthenticated`, mínimo de instancias 0) con suscripción **push autenticada** | `uvicorn app.worker.main:create_worker_app --factory`; `POST /pubsub/push` y `GET /salud`, sin OpenAPI |
| Conciliación | Cloud Run Job `stockalert-conciliacion`, **diario** (PN-03.P2) | `python -m scripts.conciliar_alertas` |

Seguridad del consumidor, en dos barreras:
1. **IAM de Cloud Run:** solo `sa-pubsub-push` tiene `roles/run.invoker`.
2. **Aplicación:**
   - exige `Authorization: Bearer` con un ID token de Google válido;
   - verificado con `google.oauth2.id_token` (firma, caducidad, emisor `accounts.google.com`);
   - audiencia `PUBSUB_PUSH_AUDIENCIA`;
   - `email = PUBSUB_PUSH_CUENTA_SERVICIO` con `email_verified`.

Comportamiento del consumidor:
- Ignora cualquier otra cabecera de identidad.
- Sin esas dos variables **no arranca** (fallo cerrado). Un verificador simulado solo se acepta con `ENVIRONMENT=test` fuera de Cloud Run.
- **[POR VERIFICAR]** que Cloud Run entregue la cabecera `Authorization` al contenedor tras validar el token.

Respuestas al push:

| Código | Situación | Efecto en Pub/Sub |
|---|---|---|
| 204 | Procesado, duplicado o ignorado | Confirma, solo **después del commit** |
| 400 | Mensaje inválido | Reintenta y después lo envía al tema de mensajes fallidos |
| 401 / 403 | Sin token o token no válido | Reintenta |
| 413 | Cuerpo demasiado grande | Reintenta |
| 503 | Fallo transitorio | Reintenta |

Ningún error confirma el mensaje: no hay pérdidas silenciosas.

## 3. IAM y OIDC para la entrega push [POR VERIFICAR]

| Identidad | Permiso | Ámbito |
|---|---|---|
| `sa-publicador-outbox` | `roles/pubsub.publisher` | Solo el tema `stockalert-eventos` |
| | `roles/cloudsql.client`, `roles/cloudsql.instanceUser` | Instancia; rol de BD `stockalert_publicador` |
| `sa-pubsub-push` (identidad del token OIDC de la suscripción) | `roles/run.invoker` | Solo el servicio `stockalert-worker` |
| Agente de servicio de Pub/Sub (`service-PROJECT_NUMBER@gcp-sa-pubsub.iam.gserviceaccount.com`) | `roles/iam.serviceAccountTokenCreator` sobre `sa-pubsub-push` (para emitir el token OIDC); `roles/pubsub.publisher` sobre el tema de mensajes fallidos; `roles/pubsub.subscriber` sobre la suscripción principal | Recursos concretos |
| `sa-worker-alertas` (cuenta de ejecución del worker) | `roles/cloudsql.client`, `roles/cloudsql.instanceUser` | Instancia; rol de BD `stockalert_consumidor` |
| `sa-scheduler` | `roles/run.invoker` sobre los Jobs programados (publicador, conciliación y expiración) | Solo esos Jobs |

- La suscripción push lleva `pushConfig.oidcToken.serviceAccountEmail = sa-pubsub-push` y una audiencia igual a la URL del worker.
- Cloud Run valida el token con IAM. El código **no** se fía de cabeceras ni de atributos del mensaje para autenticar al remitente.
- La idempotencia del consumidor no depende del remitente: un mensaje reenviado o duplicado no repite efectos.

## 4. Cloud Scheduler (configuración prevista, sin crear)

| Trabajo | Programación (zona `America/Bogota`) | Objetivo | Identidad |
|---|---|---|---|
| Publicador del outbox | `*/5 * * * *` (PT-03) | Ejecución del Job `stockalert-publicador` (API `run.googleapis.com/.../jobs/...:run`) | `sa-scheduler` con `roles/run.invoker` sobre el Job **[POR VERIFICAR el rol exacto para ejecutar Jobs]** |
| Conciliación de alertas | Diaria, p. ej. `0 2 * * *` **(hora por decidir)** (PN-03.P2) | Job `stockalert-conciliacion` | `sa-scheduler` |
| Expiración de reservas | **Pendiente** (PN-01.C.P1) | Job con `python -m scripts.expirar_reservas --confirmar` | `sa-scheduler` |

- Todos los trabajos son idempotentes y seguros en paralelo; un solapamiento no duplica efectos.
- Cada Job devuelve un código de salida distinto de cero ante errores, para alertar en Cloud Monitoring.

## 5. Reintentos, mensajes fallidos y retención

| Punto | Comportamiento | Configuración prevista |
|---|---|---|
| Outbox → Pub/Sub | Reintentos sin límite con espera exponencial de 30 s a 1 h. El evento solo se marca publicado tras `messageIds` | Monitorizar `pendientes()`: el evento más antiguo y el número máximo de intentos |
| Pub/Sub → consumidor | 204 confirma tras el commit (procesado, duplicado o ignorado); cualquier otro código hace que Pub/Sub reintente | Suscripción push con `retryPolicy` exponencial (propuesta: 10 s a 600 s) y plazo de confirmación de 60 s **[valores por aprobar]** |
| Mensajes fallidos | `deadLetterPolicy` hacia `stockalert-eventos-fallidos`, con una suscripción **pull** de revisión manual; nada los elimina automáticamente. Un mensaje revisado y corregido puede reinyectarse; el consumidor es idempotente | `maxDeliveryAttempts` (propuesta: 10) **[por aprobar]** |
| Retención en Pub/Sub | Mínima necesaria | Por defecto 7 días en suscripciones; el tema sin retención adicional **[PENDIENTE: parámetro de Pub/Sub, no forma parte de PN-11]** |
| `outbox_evento` | Se conserva durante todo el MVP (PN-11, APROBADO 2026-12-10); sin eliminaciones automáticas | Revisión mensual del crecimiento |
| `evento_procesado` | Se conserva durante todo el MVP (PN-11); sin eliminaciones automáticas | Revisión mensual del crecimiento |
| `alerta` | Abiertas y cerradas se conservan durante todo el MVP (PN-11) | Revisión mensual del crecimiento |
| `operacion_auditoria` | Se conserva durante todo el MVP (PN-11); inmutable | Revisión mensual del crecimiento |

## 6. Matriz de roles PostgreSQL (`scripts/sql/roles_produccion.sql`)

| Rol | Cuenta de servicio | Lectura | Escritura |
|---|---|---|---|
| `stockalert_api` | `sa-api-publica` | Todas las tablas salvo `evento_procesado` | Tablas de negocio con estado (`INSERT`/`UPDATE`), incluidos `stock_minimo` y `alerta` (F4-5); trazabilidad y outbox solo `INSERT` |
| `stockalert_admin` | `sa-admin-identidades` | `sede`, `usuario`, `asignacion_rol`, `sesion`, `operacion_auditoria` | Empleados, roles y revocación de sesiones; auditoría solo `INSERT` |
| `stockalert_publicador` | `sa-publicador-outbox` | `outbox_evento` | `UPDATE` solo de `publicado_en`, `intentos`, `siguiente_intento_en` y `ultimo_error` |
| `stockalert_consumidor` | `sa-worker-alertas` (consumidor y conciliación) | `presentacion`, `lote`, `existencia`, `stock_minimo`, `alerta`, `evento_procesado` | `alerta` (`INSERT`/`UPDATE`), `evento_procesado` (`INSERT`) |

- Ningún rol tiene `DELETE`, `TRUNCATE`, `TRIGGER`, `REFERENCES` ni DDL.
- Las pruebas (`tests/test_roles_produccion.py`) ejecutan cada componente **conectado con su rol**:
  - `SET SESSION ROLE` confirmado al conectar;
  - en cada uso del pool se comprueba que `current_user` es el rol, para no operar nunca como superusuario.
- **[POR VERIFICAR]** Cloud SQL con autenticación IAM a la base de datos y la concesión de estos roles a cada usuario IAM.

## 7. Costes y recursos futuros

| Recurso | Control de costes |
|---|---|
| Pub/Sub (un tema, una suscripción y el tema de mensajes fallidos) | Volumen bajo: unos pocos eventos por movimiento; sin `orderingKey` ni retención adicional; dentro del nivel gratuito para el volumen académico **[POR VERIFICAR precios]** |
| Cloud Run Jobs y worker | Mínimo de instancias 0; máximo bajo (p. ej. 1–2); CPU solo durante la petición; tiempo máximo acotado por ejecución |
| Cloud Scheduler | Pocos trabajos; la frecuencia (pendiente) determina el coste y la carga de Cloud SQL |
| Cloud SQL | La conciliación recorre umbrales, existencias y alertas: una frecuencia excesiva aumenta la carga |
| Cloud Logging y Monitoring | Alertas por eventos pendientes antiguos, mensajes en el tema de fallidos y errores de conciliación; retención por defecto |

## 8. Pendiente antes de desplegar

Decisiones ya aprobadas el 2026-12-10: PT-03, PN-03.P1, PN-03.P2, PN-10, PN-02.P1 (umbrales) y PN-06.P1.

1. Aprobar los parámetros de Pub/Sub:
   - `retryPolicy`;
   - `maxDeliveryAttempts`;
   - plazo de confirmación;
   - hora de la conciliación diaria.
2. Retención en la base de datos: ya decidida (PN-11, APROBADO 2026-12-10). Se conserva todo durante el MVP, sin eliminaciones automáticas ni infraestructura adicional, con revisión mensual del crecimiento de las tablas y del almacenamiento de PostgreSQL. Sigue pendiente la retención de respaldos de Cloud SQL (`docs/fase3-iam-despliegue.md` §4).
3. Crear temas, suscripciones (push con OIDC y la de revisión de fallidos), Jobs, Scheduler, cuentas de servicio e IAM según §3, y conceder los roles de BD.
4. Verificar en real:
   - el token OIDC de la suscripción push;
   - que Cloud Run entregue `Authorization` al contenedor;
   - `roles/run.invoker`;
   - `topics.publish` con ADC;
   - la ejecución de Jobs desde Scheduler;
   - el tema de mensajes fallidos.
5. Pruebas de humo: un movimiento de inventario debe abrir su alerta en menos de 5 minutos más el tiempo de entrega.
