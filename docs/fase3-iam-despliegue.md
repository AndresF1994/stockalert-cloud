# Fase 3 (C10) — IAM de mínimo privilegio, seguridad y despliegue

Documento de preparación. **No se ha creado ni configurado ningún recurso de
GCP.** Lo marcado **[POR VERIFICAR]** debe confirmarse con la documentación
oficial y en el proyecto real antes de aplicarse. Los nombres de cuentas,
roles y servicios son propuestas.

## 1. Cuentas de servicio (una por componente)

| Cuenta de servicio | Componente | Estado |
|---|---|---|
| `sa-api-publica` | Cloud Run público (`app.main:create_app`) | Implementado (código) |
| `sa-admin-identidades` | Cloud Run privado (`app.admin.main:create_admin_app`) | Implementado (código, C9) |
| `sa-migraciones` | Cloud Run Job de Alembic y `scripts/sql/roles_produccion.sql` | Propuesto |
| `sa-tareas` | Cloud Run Job de expiración de reservas (`scripts.expirar_reservas`) | Propuesto (PN-01.C.P1) |
| `sa-worker-alertas` | Worker de alertas (consumidor de Pub/Sub) | No implementado (PT-03) |
| `sa-publicador-outbox` | Publicador del outbox hacia Pub/Sub | No implementado (PT-03) |
| `sa-scheduler` | Identidad con la que Cloud Scheduler invoca jobs y servicios | Propuesto |
| `sa-pubsub-push` | Token OIDC de la suscripción push hacia el worker | Propuesto |
| `sa-despliegue` | GitHub Actions mediante Workload Identity Federation (PT-04) | Propuesto |

Ninguna usa claves JSON. Cloud Run obtiene credenciales del servidor de
metadatos (ADC). La cuenta predeterminada de Compute Engine **no** se usa.

## 2. Matriz IAM

Los permisos se conceden **sobre el recurso** (servicio, secreto, tema,
suscripción o bucket) siempre que GCP lo permita, no sobre el proyecto.

| Cuenta | Permisos | Ámbito |
|---|---|---|
| `sa-api-publica` | `roles/cloudsql.client`, `roles/cloudsql.instanceUser` (autenticación IAM a la BD) | Proyecto (instancia) |
| | Rol personalizado `stockalertVerificadorSesiones` = **`firebaseauth.users.get`** (lo necesita `check_revoked=True` al crear sesiones, C6) | Proyecto |
| | `roles/run.invoker` | **Solo** el servicio privado `stockalert-admin` |
| | `roles/secretmanager.secretAccessor` | Solo los secretos que use (si no hay autenticación IAM a la BD) |
| `sa-admin-identidades` | `roles/cloudsql.client`, `roles/cloudsql.instanceUser` | Proyecto (instancia) |
| | Rol personalizado `stockalertAdministradorIdentidades` = `firebaseauth.users.get`, `firebaseauth.users.create`, `firebaseauth.users.update`, `firebaseauth.users.delete` **[POR VERIFICAR los nombres exactos y si la retirada de MFA por REST solo exige `users.update`]** | Proyecto |
| | Sin `run.invoker` sobre ningún servicio | — |
| `sa-migraciones` | `roles/cloudsql.client`, `roles/cloudsql.instanceUser`; es el usuario PROPIETARIO del esquema | Proyecto (instancia) |
| `sa-tareas` | `roles/cloudsql.client`, `roles/cloudsql.instanceUser` (rol de BD propio, a definir) | Proyecto (instancia) |
| `sa-worker-alertas` | `roles/cloudsql.client`, `roles/cloudsql.instanceUser`, `roles/pubsub.subscriber` | Solo su suscripción |
| `sa-publicador-outbox` | `roles/cloudsql.client`, `roles/cloudsql.instanceUser`, `roles/pubsub.publisher` | Solo su tema |
| `sa-scheduler` | `roles/run.invoker` (servicios) o `roles/run.invoker` sobre el job **[POR VERIFICAR: permiso para ejecutar Cloud Run Jobs]** | Solo los jobs y servicios programados |
| `sa-pubsub-push` | `roles/run.invoker` | Solo el worker |
| `sa-despliegue` | `roles/run.developer`, `roles/artifactregistry.writer`, `roles/iam.serviceAccountUser` | Solo sobre las cuentas de ejecución que despliega |
| Personas (equipo) | Sin roles básicos (Owner, Editor) en el día a día; `roles/viewer` y `roles/logging.viewer` según necesidad | Proyecto |
| Emergencia | Un Owner con MFA, acceso registrado y procedimiento de `docs/fase3-autenticacion.md` §10.5 | Proyecto |

### 2.1 `firebaseauth.users.get` y permisos administrativos

- **Necesitan `firebaseauth.users.get`:** `sa-api-publica`, que verifica la
  revocación del ID token solo en `POST /sesiones`, y `sa-admin-identidades`.
- **Solo `sa-admin-identidades`** tiene `users.create`, `users.update` y
  `users.delete`. El servicio público no puede crear, modificar ni borrar
  cuentas aunque se viera comprometido.
- **Solo `sa-api-publica`** puede invocar el servicio privado (`run.invoker`
  sobre ese servicio). Ni personas, ni `allUsers`, ni `allAuthenticatedUsers`.

## 3. Configuración de seguridad por servicio

| Servicio | Configuración |
|---|---|
| Público | `--allow-unauthenticated` (la API autentica con sesiones C6), `ENVIRONMENT=cloud`, `AUTH_MODE=identity_platform`, `GCP_PROJECT_ID`, `ADMIN_SERVICE_URL` (https), cuenta `sa-api-publica` |
| Privado | `--no-allow-unauthenticated` (IAM exige `run.invoker`), comando `uvicorn app.admin.main:create_admin_app --factory --host 0.0.0.0 --port 8000` sobre la misma imagen, `ENVIRONMENT=cloud`, `AUTH_MODE=identity_platform`, `GCP_PROJECT_ID`, cuenta `sa-admin-identidades`, sin OpenAPI ni `/docs` |
| Privado (ingress) | **[PENDIENTE de decisión]** `--ingress=internal` exige que el público salga por la VPC (Direct VPC egress); sin ello, la protección es solo IAM más la revalidación de la sesión |
| Ambos | Usuario no root (Dockerfile), sin `FIREBASE_AUTH_EMULATOR_HOST`, sin `AUTH_MODE=dev` (Settings lo rechaza en la nube), HTTPS gestionado por Cloud Run |

Las salvaguardas del código ya probadas son estas:
- `Settings` rechaza `dev` y el emulador en la nube, y exige `ADMIN_SERVICE_URL` con https.
- Ningún simulador se acepta fuera de `ENVIRONMENT=test` ni en Cloud Run.
- El servicio privado no arranca sin gestor real ni en modo `dev`.

## 4. Cloud SQL y roles de base de datos

- Script `scripts/sql/roles_produccion.sql`, probado en `tests/test_roles_produccion.py`:
  - `stockalert_api`: lectura, alta y modificación de tablas con estado. Solo `SELECT` e `INSERT` en las de trazabilidad, `operacion_auditoria` incluida.
  - `stockalert_admin`: solo `usuario`, `asignacion_rol`, `sesion` (sin crear sesiones), `sede` (lectura) y alta en la auditoría.
  - `stockalert_publicador` (F4-2, para `sa-publicador-outbox`): `SELECT` del outbox y `UPDATE` solo de `publicado_en`, `intentos`, `siguiente_intento_en` y `ultimo_error`.
  - `stockalert_consumidor` (F4-3, para `sa-worker-alertas`): lectura de presentaciones, lotes, existencias y umbrales; escritura solo en `alerta` y `evento_procesado`.
  - Ningún rol tiene `DELETE`, `TRUNCATE`, `TRIGGER`, `REFERENCES` ni DDL.
  - **Retención (PN-11, APROBADO 2026-12-10):** `operacion_auditoria`, `outbox_evento`, `evento_procesado` y `alerta` se conservan durante todo el MVP, sin eliminaciones automáticas ni infraestructura adicional. Se revisa mensualmente el crecimiento de las tablas y el almacenamiento de Cloud SQL.
  - La prueba ejecuta ambos servicios con esos roles, comprueba que funcionan y que la auditoría no puede modificarse, borrarse ni truncarse.
- Autenticación IAM a la base de datos, sin contraseñas. Cada usuario IAM recibe su rol de grupo (`GRANT stockalert_api TO "sa-api-publica@…"`) **[POR VERIFICAR el formato del usuario IAM en Cloud SQL]**.
- Las migraciones solo las ejecuta `sa-migraciones`. Las aplicaciones nunca son propietarias de las tablas.
- Conexión por el conector de Cloud SQL o IP privada; sin IP pública abierta. SSL obligatorio.
- **Respaldos:** backups automáticos diarios con recuperación a un punto en el tiempo; la retención de los respaldos (días de backups y de recuperación a un punto en el tiempo, y exportaciones) sigue **[PENDIENTE]** y no forma parte de PN-11. Las exportaciones van a un bucket con retención bloqueada que solo puede escribir el agente de servicio de Cloud SQL. Hay que probar una restauración antes de producción.

## 5. Secretos

- Con autenticación IAM a la base de datos no hay contraseña. Si se usara, iría en Secret Manager, con acceso solo para la cuenta que la usa y versión fija.
- No hay más secretos de aplicación. Los secretos de sesión y CSRF se generan por sesión y solo se guarda su hash.
- Nunca: claves JSON de cuentas de servicio, `.env` en la imagen o en el repositorio, ni secretos en variables de GitHub (se usa Workload Identity Federation).

## 6. Auditoría y registros

- Auditoría de negocio y seguridad en `operacion_auditoria` (C7 y C9), inmutable por trigger y por permisos de base de datos.
- Cloud Audit Logs:
  - Admin Activity siempre activo.
  - Habilitar Data Access para Identity Platform y Cloud SQL **[POR VERIFICAR coste]**, para dejar rastro de los cambios de cuentas y de los accesos de emergencia.
- Cloud Logging: los registros de la aplicación no contienen tokens, cookies ni secretos (probado). Alertas recomendadas en Cloud Monitoring:
  - picos de `INICIO_SESION_RECHAZADO` y `CSRF_RECHAZADO`;
  - cualquier `IDENTIDAD_SINCRONIZACION_PENDIENTE` o `EMPLEADO_CREACION_INCONSISTENTE`;
  - errores 5xx.

## 7. Controles de costos

- **Cloud Run:**
  - `min-instances=0`;
  - `max-instances` bajo, para acotar costes y el impacto de un abuso (p. ej. 3 en el público y 1 en el privado);
  - CPU asignada solo durante la petición.
- **Cloud SQL:**
  - la instancia más pequeña adecuada al proyecto académico;
  - aumento automático de almacenamiento con límite;
  - detener la instancia fuera de los periodos de uso, si el proyecto lo admite.
- **Presupuesto:** de facturación, con alertas al 50 %, 90 % y 100 %.
- **Registros:** retención por defecto y exclusión de los de `/salud` **[POR VERIFICAR]**.
- **Artifact Registry:** política de limpieza de imágenes antiguas.
- **Identity Platform:**
  - TOTP sin SMS (sin coste por mensaje);
  - límites de usuarios activos según el nivel **[POR VERIFICAR precios]**.
- **Pub/Sub y Scheduler:** pocos trabajos; la retención de mensajes es un parámetro de Pub/Sub **[PENDIENTE]**, no forma parte de PN-11.
- **Costes que añade C6:**
  - cada petición autenticada escribe en `sesion` (su retención no forma parte de PN-11 y sigue pendiente);
  - limpieza periódica de sesiones antiguas pendiente.

## 8. Pasos pendientes para el despliegue (ninguno realizado)

1. Crear el proyecto y el presupuesto, y habilitar las APIs (Run, SQL Admin, Identity Toolkit, Secret Manager, Artifact Registry, Pub/Sub, Scheduler).
2. Configurar Identity Platform:
   - correo y contraseña, sin registro público;
   - TOTP habilitado;
   - verificación de correo;
   - dominios autorizados.
3. Crear las cuentas de servicio y los roles personalizados de §2.
4. Crear Cloud SQL con IP privada, backups y PITR. Ejecutar las migraciones (`sa-migraciones`) y `roles_produccion.sql`, y vincular los usuarios IAM.
5. Construir la imagen en Artifact Registry y desplegar el servicio privado (`--no-allow-unauthenticated`). Conceder `run.invoker` solo a `sa-api-publica`.
6. Desplegar el servicio público con `ADMIN_SERVICE_URL`.
7. Crear el primer administrador. No hay API para ello: procedimiento de emergencia de `docs/fase3-autenticacion.md` §10.5 y alta manual en BD, con dos personas y acta.
   - Inventario ficticio de demostración (opcional, **después** de este paso): `python -m scripts.cargar_datos_simulados --admin-uid UID --diagnostico` (solo lecturas) y, si es apto, sin `--diagnostico`.
     - Atribuye los movimientos iniciales y el bloqueo a ese administrador global activo, no crea usuarios `dev-*` ni umbrales, y audita la carga.
     - Solo escribe sobre una base sin sedes, catálogo ni inventario; rechaza cargas parciales o datos ajenos. Es idempotente y usa un bloqueo consultivo.
     - Requiere un rol con INSERT en `sede` (p. ej. `sa-migraciones`): `stockalert_api` no lo tiene.
8. Verificar en real los puntos [POR VERIFICAR]:
   - revocación y `firebaseauth.users.get`;
   - renovación de tokens con TOTP;
   - API REST de MFA;
   - `X-Serverless-Authorization`;
   - cookies `__Host-` con el dominio del frontend.
9. Ejecutar pruebas de humo y una prueba de restauración del backup.
10. Pendiente fuera de C10: el frontend (fase 5), el worker de alertas y el publicador del outbox (PT-03), y la expiración periódica (PN-01.C.P1).

> Las pruebas automáticas usan simuladores y el PostgreSQL local: **no
> demuestran** la configuración IAM real de GCP. Esa verificación queda en el
> paso 8.
