# Fase 4 (F4-6) — Integración de eventos y alertas con GCP (preparación)

Documento de diseño. **No se ha creado, activado ni configurado ningún
recurso de GCP**, no se han generado credenciales y las pruebas no hacen
llamadas reales. Las decisiones marcadas **[PENDIENTE]** requieren aprobación.
Lo marcado **[POR VERIFICAR]** debe comprobarse en GCP real.

## 1. Componentes implementados (código, sin desplegar)

| Componente | Código | Estado |
|---|---|---|
| Evaluación de stock mínimo | `app/services/alertas.py` (F4-1) | Implementado |
| Publicador del outbox | `app/services/publicador_outbox.py` (F4-2) | Implementado; ejecución pendiente de PT-03 |
| Consumidor idempotente | `app/services/consumidor_eventos.py` (F4-3) | Implementado; transporte pendiente de PT-03 |
| Vencimientos y conciliación | `app/services/conciliacion.py`, `scripts/conciliar_alertas.py` (F4-4) | Implementado (30 días y ejecución diaria, aprobados) |
| API de alertas y umbrales | `app/api/routers/alertas.py` (F4-5) | Implementado |
| Adaptadores Pub/Sub | `app/eventos/pubsub.py` (F4-6): `PublicadorPubSub` (API REST `topics.publish`, ADC, sin dependencias nuevas) y `respuesta_push` (envoltura push → código HTTP) | Preparado; sin endpoint publicado |

## 2. Diseño previsto en Cloud Run [PENDIENTE: PT-03]

PT-03 sigue abierto. Opciones que el diseño admite sin cambiar el núcleo:

| Opción | Publicador del outbox | Consumidor |
|---|---|---|
| A (recomendada para revisión) | Cloud Run Job `stockalert-publicador` invocado por Cloud Scheduler; cada ejecución llama a `publicar_pendientes` hasta vaciar o agotar un tiempo | Servicio Cloud Run **privado** `stockalert-worker` con suscripción **push** autenticada con OIDC; un endpoint que llame a `respuesta_push` |
| B | Proceso continuo (servicio con instancias mínimas) | Suscripción **pull** desde un Job o servicio con `procesar_lote` |

Notas:
- La opción A no tiene coste en reposo (mínimo de instancias 0). La latencia del aviso depende de la frecuencia del Job.
- La opción B reduce la latencia, pero tiene coste continuo.
- En ambos casos, la conciliación (F4-4) cubre los eventos perdidos.
- El endpoint push **no existe todavía**. Cuando se cree:
  - va en un servicio aparte del público, nunca en `app.main`;
  - con `--no-allow-unauthenticated` e ingress restringido.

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

## 4. Cloud Scheduler [PENDIENTE: PN-03.P2, PN-01.C.P1, PT-03]

| Trabajo | Comando | Frecuencia |
|---|---|---|
| Publicador del outbox (opción A) | Job con `publicar_pendientes` | **Por decidir** (PT-03) |
| Conciliación de alertas | `python -m scripts.conciliar_alertas` (exige `ALERTA_VENCIMIENTO_DIAS`) | **Por decidir** (PN-03.P2; "diaria" es solo una propuesta) |
| Expiración de reservas | `python -m scripts.expirar_reservas --confirmar` | **Por decidir** (PN-01.C.P1) |

- Todos los trabajos son idempotentes y seguros en paralelo; un solapamiento no duplica efectos.
- El script de conciliación devuelve un código de salida distinto de cero si hubo errores, para alertar en Cloud Monitoring.

## 5. Reintentos, mensajes fallidos y retención

| Punto | Comportamiento | Configuración prevista |
|---|---|---|
| Outbox → Pub/Sub | Reintentos sin límite con espera exponencial de 30 s a 1 h. El evento solo se marca publicado tras `messageIds` | Monitorizar `pendientes()`: el evento más antiguo y el número máximo de intentos |
| Pub/Sub → consumidor | 204 confirma (procesado, duplicado o ignorado); 400 para un mensaje inválido; 503 para un fallo transitorio | Política de reintentos con espera exponencial (p. ej. 10 s a 600 s) **[POR DECIDIR]** |
| Mensajes fallidos | Tras `maxDeliveryAttempts`, el mensaje pasa al tema `stockalert-eventos-fallidos` con una suscripción para revisión manual | Número de intentos **[POR DECIDIR]**; se revisan antes de descartarlos, nunca se pierden en silencio |
| Retención en Pub/Sub | Mínima necesaria | Por defecto 7 días en suscripciones; el tema sin retención adicional **[POR DECIDIR]** |
| `outbox_evento` | Crece sin límite: no hay borrado (el rol no tiene DELETE) | Purga de eventos publicados antiguos con un rol de mantenimiento aparte **[PENDIENTE, PN-11]** |
| `evento_procesado` | Crece sin límite | Conservar al menos la ventana de reentrega de Pub/Sub y purgar después **[PENDIENTE, PN-11]** |
| `alerta` | Las cerradas se conservan como historial | Retención **[PENDIENTE, PN-11]** |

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

1. Aprobar PT-03 (modalidad del publicador y del consumidor) y crear el endpoint push en un servicio privado aparte, si se elige push.
2. Fijar PN-03.P1 (`ALERTA_VENCIMIENTO_DIAS`) y PN-03.P2 (frecuencia de conciliación).
3. Fijar los parámetros de reintentos, `maxDeliveryAttempts` y retención (PN-11).
4. Decidir PN-10 (canal de avisos; hoy solo en la aplicación) y PN-02.P1 (quién administra umbrales; hoy solo el administrador, de forma provisional).
5. Crear temas, suscripciones, cuentas de servicio e IAM según §3. Verificar en real:
   - el token OIDC de la suscripción push;
   - `X-Serverless-Authorization` y `roles/run.invoker`;
   - la API REST `topics.publish` con ADC;
   - el tema de mensajes fallidos.
