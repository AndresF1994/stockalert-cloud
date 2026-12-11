# Carga del inventario demo en GCP [PROPUESTA]

Procedimiento propuesto para cargar el inventario **ficticio** (3 sedes,
7 medicamentos, 10 lotes y 17 existencias) en Cloud SQL con un Cloud Run Job.

**Estado:** nada de este documento se ha ejecutado. No hay job, cuenta de
servicio, usuario de base de datos ni secreto creados. Cada paso marcado como
*autorizado* exige la autorización explícita de la persona responsable
(CLAUDE.md §1).

Código implicado:
- `scripts/carga_demo.py`: punto de entrada exclusivo del job.
- `scripts/cargar_datos_simulados.py`: lógica, diagnóstico y prevalidación.
- `scripts/sql/rol_carga_demo.sql`: rol PostgreSQL temporal.
- Pruebas: `tests/test_carga_demo_admin_real.py`, contra el PostgreSQL local. **No** prueban Cloud SQL, IAM ni Cloud Run.

## 1. Garantías del script

- **Sin usuarios `dev-*`.**
  - `scripts.carga_demo` siempre exige `--admin-uid`.
  - El rol de base de datos no tiene INSERT en `usuario` ni en `asignacion_rol`.
- **Atribución a un administrador real.**
  - Los movimientos iniciales y el bloqueo se atribuyen al administrador global indicado.
  - Ese administrador debe existir, estar activo y ser global; su uid no puede empezar por `dev-`.
  - La carga queda registrada en `operacion_auditoria` (`CARGA_DATOS_SIMULADOS`).
- **Sin umbrales de stock mínimo.** F4-1 prohíbe inventarlos; los fija el administrador desde la aplicación.
- **Prevalidación:** el script clasifica la base en uno de estos estados antes de escribir.

  | Estado | Significado | Escribe |
  |---|---|---|
  | `VACIA` | Sin sedes, catálogo, inventario, movimientos ni reservas | Sí, con `--confirmar-carga` |
  | `COMPLETA` | Carga íntegra: conteos **y** contenido idénticos a una carga recién hecha | No; no hay nada que hacer |
  | `ALTERADA` | Conteos correctos, pero el contenido difiere | No; revisión manual |
  | `PARCIAL` | Faltan o sobran datos ficticios | No; revisión manual |
  | `CONFLICTO` | Datos que no son los ficticios | No; no se mezclan |

  Para dar una carga por `COMPLETA` se comparan:
  - sedes: nombre y estado;
  - catálogo, banderas regulatorias (control especial, fórmula, cadena de frío) y presentación activa;
  - lote: presentación y fabricante;
  - vencimientos, por su **desfase relativo**, porque dependen del día de la carga;
  - por cada existencia: cantidad física, cantidad reservada (0) y bloqueo (solo SUR/LOR-B2);
  - movimientos: número, tipos y detalles; ningún movimiento posterior a la carga;
  - un solo bloqueo, con la misma autoría que la carga;
  - ninguna reserva.

  En cuanto la demo se usa, su estado pasa a `ALTERADA`: el script la deja intacta y nunca la recarga.
- **Idempotencia y concurrencia.**
  - Todo ocurre en una única transacción con `pg_advisory_xact_lock`.
  - Si dos ejecuciones simultáneas compiten, una carga y la otra encuentra `COMPLETA`.
  - Si la carga falla, no queda nada escrito.
- **Diagnóstico.** `--diagnostico` solo lee, en una transacción `READ ONLY`. Devuelve código 0 si el estado es `VACIA` o `COMPLETA`, y 2 en los demás casos.
- **Confirmación.** En un entorno cloud, la escritura exige `--confirmar-carga`.

## 2. Identidades: cuenta de servicio de GCP y usuario o rol de base de datos

Son tres cosas distintas:

| Identidad | Qué es | Qué puede hacer |
|---|---|---|
| `sa-carga-demo@PROYECTO.iam.gserviceaccount.com` | Cuenta de servicio de GCP, la identidad del job | IAM de GCP: leer **un** secreto. No tiene ningún permiso dentro de PostgreSQL |
| Usuario de base de datos (`carga_demo`, o el usuario IAM `sa-carga-demo@PROYECTO.iam`) | Credencial de inicio de sesión en PostgreSQL | Solo lo que le da el rol del que es miembro |
| `stockalert_carga_demo` | Rol PostgreSQL `NOLOGIN` (`rol_carga_demo.sql`) | Los privilegios mínimos de la carga (§3) |

Para el usuario de base de datos hay dos opciones:

- **Opción A, recomendada sin añadir dependencias:**
  - un usuario con contraseña (`carga_demo`), miembro de `stockalert_carga_demo`;
  - su `DATABASE_URL` se guarda en Secret Manager, con versión fija.
- **Opción B, autenticación IAM a la base de datos:**
  - el código conecta con `psycopg` directo y no incluye el Cloud SQL Python Connector;
  - por tanto, exigiría un sidecar del Cloud SQL Auth Proxy con `--auto-iam-authn`, o una dependencia nueva;
  - el proxy además necesita `roles/cloudsql.client` y `roles/cloudsql.instanceUser`.
  - Esta opción queda fuera de esta propuesta.

> **[POR VERIFICAR]** Cómo se conectan los servicios ya desplegados (con contraseña en Secret Manager o con IAM). La carga debe usar su **propio** usuario, nunca el de `stockalert_api`, que además no tiene INSERT en `sede`.

## 3. Permisos PostgreSQL mínimos (probados en local)

Los aplica el rol **propietario** del esquema (el de las migraciones):
`scripts/sql/rol_carga_demo.sql`. Es idempotente.

- **SELECT:**
  - `sede`, `fabricante`, `medicamento`, `presentacion`, `lote`, `existencia`;
  - `movimiento`, `movimiento_detalle`, `bloqueo_existencia`, `reserva`;
  - `usuario`, `asignacion_rol` (para validar el administrador).
- **INSERT:**
  - `sede`, `fabricante`, `medicamento`, `presentacion`, `lote`, `existencia`;
  - `movimiento`, `movimiento_detalle`, `bloqueo_existencia`, `operacion_auditoria`.
- **SELECT (id, registrado_en)** en `operacion_auditoria`: lo exige el `RETURNING` del alta, sin leer la auditoría.
- **UPDATE**, solo de `existencia.cantidad_fisica`, `bloqueada` y `actualizada_en`.
- **Nada más:**
  - sin INSERT en `usuario`, `asignacion_rol`, `stock_minimo`, `reserva`, `alerta`, `sesion` ni `outbox_evento`;
  - sin DELETE, TRUNCATE, TRIGGER, REFERENCES, DDL ni LOGIN.

La prueba `test_la_carga_funciona_solo_con_el_rol_minimo` ejecuta el diagnóstico y la carga con ese rol. Otras pruebas comprueban que el rol no puede:
- crear usuarios;
- borrar;
- modificar movimientos ni `cantidad_reservada`;
- leer la auditoría.

Alta, con autorización, como propietario del esquema y opción A:

```sql
\i scripts/sql/rol_carga_demo.sql
CREATE ROLE carga_demo LOGIN PASSWORD '<generada; solo en Secret Manager>';
GRANT stockalert_carga_demo TO carga_demo;
```

Retirada tras la verificación (§6, paso 7):

```sql
REVOKE stockalert_carga_demo FROM carga_demo;
DROP ROLE carga_demo;
-- y lo indicado al final de rol_carga_demo.sql
```

## 4. Cloud Run Job propuesto

### Cuenta de servicio `sa-carga-demo`

| Permiso | Ámbito |
|---|---|
| `roles/secretmanager.secretAccessor` | **Solo** el secreto `stockalert-carga-demo-database-url` |
| Ninguno más | Sin `cloudsql.*` (opción A, IP privada), sin Pub/Sub, sin Identity Platform, sin roles de proyecto |

### Personas

- Quien crea el job necesita `roles/run.developer` sobre el job y `roles/iam.serviceAccountUser` sobre `sa-carga-demo`.
- Quien lo ejecuta. Los roles se conceden **sobre el job** `stockalert-carga-demo`, nunca sobre el proyecto, y se retiran en el paso 7 de §6:

  | Rol | Permite | A quién |
  |---|---|---|
  | `roles/run.jobsExecutor` | Ejecutar el job con su configuración, es decir, solo el diagnóstico (argumentos por defecto) | Personas que deban comprobar el estado |
  | `roles/run.jobsExecutorWithOverrides` | Ejecutar el job **anulando** argumentos, variables de entorno, número de tareas o tiempo máximo; lo necesita la carga (`--args=…,--confirmar-carga`) | **Solo el operador autorizado** que figure en el acta (§6, paso 4), durante la ventana de la carga |

  `roles/run.jobsExecutorWithOverrides` permite ejecutar cualquier comando que acepte la imagen con la cuenta `sa-carga-demo` y su secreto. Por eso:
  - no se concede de forma permanente ni a grupos;
  - se revoca después de la carga.

### Creación (con autorización; los valores en mayúsculas son marcadores)

```bash
gcloud run jobs create stockalert-carga-demo \
  --region=REGION \
  --image=REGION-docker.pkg.dev/PROYECTO/REPOSITORIO/api@sha256:DIGEST \
  --service-account=sa-carga-demo@PROYECTO.iam.gserviceaccount.com \
  --command=python \
  --args=-m,scripts.carga_demo,--admin-uid,UID_ADMIN,--diagnostico \
  --set-secrets=DATABASE_URL=stockalert-carga-demo-database-url:1 \
  --set-env-vars=ENVIRONMENT=cloud,AUTH_MODE=identity_platform,GCP_PROJECT_ID=PROYECTO,CHAIN_TIMEZONE=America/Bogota \
  --network=RED --subnet=SUBRED --vpc-egress=private-ranges-only \
  --tasks=1 --parallelism=1 --max-retries=0 --task-timeout=600s
```

Esta configuración incluye las siguientes salvaguardas:

- **Conexión VPC:**
  - Direct VPC egress (`--network`, `--subnet`, `private-ranges-only`) hacia la IP privada de Cloud SQL;
  - sin IP pública ni conector serverless adicional.
- **Secret Manager:**
  - el secreto tiene versión **fija** (`:1`, nunca `latest`);
  - solo `sa-carga-demo` puede leerlo;
  - `DATABASE_URL` usa el driver `postgresql+psycopg://` y `sslmode=require`. **[POR VERIFICAR]** la configuración SSL de la instancia.
- **Diagnóstico por defecto:** sin anular los argumentos, el job solo hace el diagnóstico.
- **Reintentos:** `--max-retries=0` y una sola tarea. La carga es idempotente, pero un fallo se revisa antes de repetirla.
- **Datos en el repositorio:** el uid del administrador es un identificador, no un secreto, pero no se versiona: solo se usa el marcador.

## 5. Evitar la imagen antigua `api:v3`

1. **Imagen por digest:** el job apunta a `api@sha256:…` construida desde el commit de `main` que integra este PR, nunca a `:v3`, `:latest` ni otra etiqueta mutable. Se anotan el digest y el SHA del commit en el acta.
2. **Punto de entrada nuevo:**
   - el job ejecuta `python -m scripts.carga_demo`, que no existe en `api:v3`;
   - con una imagen antigua, el job falla con `No module named scripts.carga_demo` **antes de conectar a la base**.
   - El script antiguo `scripts.cargar_datos_simulados` de esa imagen **ignoraba los argumentos y creaba usuarios `dev-*`**: no debe usarse nunca en el job.
3. **Comprobación antes de cada ejecución:**

   ```bash
   gcloud run jobs describe stockalert-carga-demo --region=REGION \
     --format='value(spec.template.spec.template.spec.containers[0].image)'
   ```

   Debe mostrar exactamente `…/api@sha256:DIGEST` anotado. Si no, se aborta.
4. **El diagnóstico va primero:** con la imagen correcta, imprime `Modo: administrador real (…)` y el estado. Si la salida no tiene ese formato, se aborta.

## 6. Secuencia

Requisitos previos:
- PR integrado y migraciones en `head`;
- primer administrador creado (`docs/fase3-iam-despliegue.md` §8, paso 7; según el responsable, ya existe y funciona);
- imagen construida y digest anotado.

| # | Paso | Escribe en Cloud SQL | Criterio para continuar |
|---|---|---|---|
| 1 | *Autorizado:* aplicar `rol_carga_demo.sql`, crear `carga_demo`, guardar el secreto y crear el job (§3 y §4) | Solo roles | Se aborta si `describe` no muestra el digest anotado |
| 2 | **Diagnóstico sin escrituras:** `gcloud run jobs execute stockalert-carga-demo --region=REGION --wait`, y revisar los logs | No (`READ ONLY`) | `Estado de la base: VACIA` y `apto para cargar`; cualquier otro resultado detiene el proceso |
| 3 | **Respaldo bajo demanda, inmediatamente antes de la carga:** `gcloud sql backups create --instance=stockalert-pg --description="antes de carga demo"`; después, `gcloud sql backups list --instance=stockalert-pg` | No | Respaldo `SUCCESSFUL`; anotar su id y su hora de fin en el acta. Es el **único** punto de vuelta atrás (ver «Restauración desde un respaldo») |
| 4 | **Autorización de la carga:** acta con responsable, fecha, digest, id del respaldo y resultado del diagnóstico | No | Autorización explícita |
| 5 | **Carga:** `gcloud run jobs execute stockalert-carga-demo --region=REGION --wait --args=-m,scripts.carga_demo,--admin-uid,UID_ADMIN,--confirmar-carga` | Sí, en una sola transacción | `Datos simulados cargados: 3 sedes, 10 lotes, 17 existencias.` |
| 6 | **Verificación posterior** (detalle abajo) | No | Todo coincide |
| 7 | **Retirada:** borrar el job, deshabilitar la versión del secreto, retirar el rol y el usuario de la base, y retirar `secretAccessor`, `roles/run.jobsExecutor` y `roles/run.jobsExecutorWithOverrides` | Solo roles | — |

En el paso 6 se verifica lo siguiente:
- Repetir el paso 2. Debe dar `COMPLETA` y `la carga íntegra ya existe`. Un aviso de otro administrador o un estado `ALTERADA` se investigan.
- En la aplicación, con el administrador:
  - aparecen tres sedes;
  - el inventario de Centro, Norte y Sur tiene 8, 4 y 5 filas;
  - Sur/LOR-B2 está bloqueado;
  - ACE-V0 figura como vencido;
  - la insulina tiene `disponible_para_venta` = 0.
- En la auditoría hay un registro `CARGA_DATOS_SIMULADOS`.
- Las alertas de vencimiento llegan con la conciliación programada. No se generan a mano ni se inventan umbrales.

Si algo falla:
- **El paso 5 falla:** la transacción se revierte. Repetir el diagnóstico debe dar `VACIA`.
- **El diagnóstico da `PARCIAL`, `ALTERADA` o `CONFLICTO`:** no se reintenta; se revisa a mano.
  - Ningún rol de la aplicación puede borrar.
  - La única vuelta atrás completa es restaurar un respaldo (abajo), con autorización.

### Restauración desde un respaldo

En `stockalert-pg` los respaldos automáticos están habilitados, pero **PITR (recuperación a un punto en el tiempo) estaba deshabilitado** en la última verificación. Mientras siga así, se aplica lo siguiente:

- **Puntos de restauración:** solo se puede volver al instante exacto de un respaldo, ya sea el automático diario o el creado en el paso 3. No es posible elegir un momento intermedio.
- **Pérdida de datos:** todo lo escrito entre el respaldo y la restauración se pierde, no solo la carga demo:
  - sesiones;
  - auditoría;
  - cambios de empleados o del administrador;
  - alertas y cualquier otra operación.
  - Por eso el respaldo se crea **justo antes** de la carga y se evita otra actividad en esa ventana.
- **Habilitar PITR** sería un cambio en Cloud SQL. Queda fuera de esta propuesta y requiere su propia autorización.

La restauración, con autorización explícita, se hace así:

```bash
gcloud sql backups list --instance=stockalert-pg          # localizar el id anotado en el acta
gcloud sql backups restore ID_RESPALDO --restore-instance=stockalert-pg
```

> **Riesgo: sobrescribe TODA la instancia.**
> - Restaurar sobre `stockalert-pg` reemplaza **todas las bases de datos** de la instancia por su contenido en el momento del respaldo.
> - No se puede limitar a unas tablas ni deshacer solo la carga.
> - Durante la restauración, la instancia no está disponible para la API, el servicio privado, el publicador ni el consumidor.
> - La operación no se puede deshacer, salvo con otro respaldo anterior.

Para reducir el riesgo:
1. Antes de restaurar, crear un respaldo bajo demanda del estado actual. Así la restauración también tiene vuelta atrás.
2. Si solo hay que inspeccionar el respaldo, restaurarlo en **otra** instancia (`--restore-instance=OTRA_INSTANCIA --backup-instance=stockalert-pg`). Esa instancia debe existir y su creación también requiere autorización. Así se evita sobrescribir `stockalert-pg`.
3. Detener o pausar antes las escrituras (servicios y jobs) y, al terminar, comprobar las migraciones (`alembic current`), el administrador y el diagnóstico.
