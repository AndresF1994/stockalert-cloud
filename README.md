# StockAlert Cloud

Sistema de gestión de inventarios farmacéuticos multi-sede.

## Objetivo
Desarrollar una plataforma para administrar medicamentos,
lotes, existencias y reservas entre droguerías de una misma
cadena, utilizando servicios de Google Cloud Platform.

## Tecnologías previstas
- Python y FastAPI
- PostgreSQL
- Google Cloud Run
- Google Cloud SQL
- Identity Platform
- Pub/Sub
- Cloud Scheduler
- GitHub y Claude Code

## Proyecto académico
Asignatura: Computación en la Nube
Nivel: Maestría

---

## Estado: Fase 2 — API de reservas (en revisión)

Implementado: modelo relacional completo (incluye reservas, outbox, alertas y
auditoría), API de inventario (módulos 1–9), API HTTP de reservas entre sedes
(fase 2), comando manual de expiración y pruebas contra PostgreSQL real. Reglas y decisiones:
[CLAUDE.md](CLAUDE.md) y [docs/01-alcance.md](docs/01-alcance.md).

### Estructura
```
app/
  api/            routers FastAPI y dependencias (auth, sesión, idempotencia)
  core/config.py  configuración por variables de entorno
  db/session.py   engine (lock_timeout por conexión)
  models/         entidades SQLAlchemy
  schemas/        validación Pydantic
  repositories/   bloqueos ordenados (FOR UPDATE) y consultas
  services/       reglas de negocio y límites de transacción
alembic/          migraciones (0001_esquema_inicial)
scripts/          PostgreSQL embebido, datos simulados y expiración manual de reservas
tests/            pruebas con PostgreSQL real
```

### Instalación (Python 3.12)
```bash
python -m venv .venv
.venv/Scripts/activate            # Windows; en Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env              # valores ficticios; nunca versionar .env
```

### PostgreSQL
- **Con Docker:** `docker compose up -d db` (usa `POSTGRES_*` de `.env`).
- **Sin Docker:** `python -m scripts.postgres_local start` inicia un
  PostgreSQL 16 embebido en `.pgdata/` e imprime la `DATABASE_URL` a usar;
  `python -m scripts.postgres_local stop` lo detiene.

### Migraciones y datos simulados
```bash
alembic upgrade head
python -m scripts.cargar_datos_simulados   # idempotente
```
Crea Droguería Centro, Norte y Sur con productos disponibles, agotados,
bloqueados y vencidos, y usuarios de desarrollo `dev-admin`, `dev-op-centro`,
`dev-op-norte`, `dev-op-sur` (sin contraseñas).
En la nube no se crean usuarios `dev-*`: se exige `--admin-uid` de un administrador ya inicializado
(admite `--diagnostico`, sin escrituras). Ver `docs/fase3-iam-despliegue.md` §8.

### API
```bash
uvicorn app.main:create_app --factory --reload   # http://localhost:8000/docs
# Servicio privado de administración de identidades (fase 3, C9; solo identity_platform):
# uvicorn app.admin.main:create_admin_app --factory
# IAM, roles de BD y despliegue: docs/fase3-iam-despliegue.md (scripts/sql/roles_produccion.sql)
# Eventos y alertas (fase 4): docs/fase4-eventos-despliegue.md
# Conciliación manual de alertas (exige ALERTA_VENCIMIENTO_DIAS salvo --solo-stock):
# python -m scripts.conciliar_alertas
# Publicador del outbox (Cloud Run Job): python -m scripts.publicar_outbox
# Consumidor push privado: uvicorn app.worker.main:create_worker_app --factory
```
Autenticación de desarrollo (`AUTH_MODE=dev`): cabecera `X-Usuario-Uid`. Solo
se admite con `ENVIRONMENT=local` o `test`; la configuración se rechaza con
`ENVIRONMENT=cloud` o si hay variables de Cloud Run (`K_SERVICE`,
`CLOUD_RUN_JOB`, …). `AUTH_MODE=identity_platform` exige `GCP_PROJECT_ID`,
Application Default Credentials y un ID token verificado por `firebase-admin`,
reciente y con segundo factor TOTP (si no, 403 `MFA_REQUERIDO`), que solo se
envía como `Authorization: Bearer` a `POST /sesiones` para crear una sesión de
servidor. El resto de endpoints usa la cookie de sesión (inactividad máxima de
15 minutos) y `X-CSRF-Token` en escrituras (ver `docs/fase3-autenticacion.md`).
Todavía no es apto para producción (fase 3 en curso). Las operaciones que
modifican stock exigen `Idempotency-Key`.

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/salud` | Estado |
| GET | `/sedes`, `/sedes/{id}` | Sedes |
| GET/POST | `/fabricantes` | Fabricantes |
| GET/POST | `/medicamentos`, GET `/medicamentos/{id}` | Medicamentos |
| GET/POST | `/presentaciones`, GET `/presentaciones/{id}` | Presentaciones |
| GET/POST | `/lotes`, GET `/lotes/{id}` | Lotes |
| PATCH | `/lotes/{id}/vencimiento` | Corrección de vencimiento (admin, auditada) |
| GET | `/sedes/{id}/inventario` | Inventario administrativo por lote; incluye agotados (`incluir_agotados=false` los oculta) |
| GET | `/sedes/{id}/movimientos` | Movimientos de la sede |
| GET | `/sedes/{id}/sugerencia-fefo` | Lotes sugeridos (FEFO) |
| POST | `/sedes/{id}/entradas` | Entrada (idempotente) |
| POST | `/sedes/{id}/salidas` | Salida (idempotente) |
| POST | `/sedes/{id}/ajustes` | Ajuste, con liberación de reservas (idempotente) |
| POST | `/sedes/{id}/lotes/{lote_id}/bloqueo`, `/desbloqueo` | Bloqueo de lote (admin, provisional) |
| GET | `/disponibilidad?presentacion_id=` | Disponibilidad comercial multisede: `disponible_para_venta` excluye reservadas, vencidas, bloqueadas, control especial, cadena de frío y presentaciones inactivas |
| POST | `/reservas` | Crear reserva (201, idempotente): solo operador de la sede solicitante (D2) |
| GET | `/reservas/{id}` | Consultar reserva, con `vencida` calculado (D1, D4) |
| GET | `/reservas/codigo/{codigo}` | Buscar por el código que presenta el cliente (D5) |
| POST | `/reservas/{id}/entrega` | Entrega (200, idempotente): operador de la sede de recogida; devuelve `movimiento_salida_id` |
| POST | `/reservas/{id}/cancelacion` | Cancelación (200, idempotente): operador de la sede solicitante o de recogida |

### Reservas (fase 2, decisiones D1–D5 aprobadas 2026-12-09)
- **Permisos:** crea solo un operador, desde su propia sede y sobre otra sede;
  el administrador no crea, entrega ni cancela. Consultan (por id o código) el
  administrador y los operadores de la sede solicitante o de recogida; una
  tercera sede recibe 403 sin datos de la reserva.
- **Códigos:** 201 creada; 200 consulta, entrega o cancelación; 401 sin
  identidad; 403 rol o sede; 404 inexistente; 409 estado final,
  `RESERVA_EXPIRADA` o concurrencia; 422 regla de negocio, idempotencia o
  validación.
- **Idempotencia:** `Idempotency-Key` obligatoria en los POST; la repetición
  devuelve la respuesta registrada (`Idempotent-Replayed: true`), incluido el
  mismo `movimiento_salida_id` de la entrega.
- **Vencimiento:** `vencida` se calcula con el reloj de PostgreSQL y no es el
  estado. Una reserva puede seguir `ACTIVA` con `vencida=true` hasta que se
  procese su expiración; el GET nunca la modifica. Una entrega o cancelación
  sobre una reserva vencida registra la expiración y responde 409.
- **Expiración manual** (la programación periódica sigue PENDIENTE, PN-01.C.P1):
  ```bash
  python -m scripts.expirar_reservas               # solo informa, no modifica
  python -m scripts.expirar_reservas --confirmar   # expira hasta --limite (100)
  ```
  Usa `DATABASE_URL` de la configuración: compruebe la base de destino (el
  comando la muestra, sin credenciales) antes de usar `--confirmar`.

### Entidades
`sede`, `fabricante`, `medicamento`, `presentacion`, `lote`, `existencia`
(F y R por sede y lote, con CHECK 0 ≤ R ≤ F), `bloqueo_existencia`, `usuario`,
`asignacion_rol`, `tipo_movimiento`, `motivo_ajuste`, `movimiento`,
`movimiento_detalle`, `reserva`, `reserva_asignacion`, `reserva_historial`,
`operacion_auditoria`, `idempotencia`, `outbox_evento`, `stock_minimo`,
`alerta`. Movimientos, historial y auditoría son inmutables (triggers).

### Pruebas
```bash
pytest                       # inicia un PostgreSQL embebido temporal
TEST_DATABASE_URL=... pytest # o una base EXCLUSIVA de pruebas (se borra su esquema)
```
Salvaguarda: con `TEST_DATABASE_URL` las pruebas se niegan a ejecutarse si el
nombre de la base no termina en `_test` o si el servidor no es local. En CI
(`CI=true`), `TEST_DATABASE_URL` es obligatoria.

### Integración continua
`.github/workflows/ci.yml` se ejecuta en cada Pull Request hacia `main`,
incluidos los borradores: al abrirse, con cada push, al reabrirse y al marcarse
como listo para revisión.
- Python 3.12 y un servicio PostgreSQL 16 efímero con credenciales ficticias;
  no usa secretos.
- Verifica Alembic en una base aparte: `upgrade head`, `check`, `downgrade base`
  y otra vez `upgrade head`.
- Ejecuta toda la suite de pytest, incluidas las pruebas de concurrencia,
  contra `stockalert_test`.
- Permisos mínimos (`contents: read`). El reporte JUnit se conserva 7 días.

### Reglas de cierre de la fase 1 (aprobadas 2026-12-08)
- **Presentaciones inactivas:** no se venden ni se entregan por reserva; no se
  desactivan con reservas activas (servicio `desactivar_presentacion`, aún sin
  endpoint); desactivar no borra nada.
- **Ajustes negativos** auditados sobre existencias no vendibles (vencidas,
  bloqueadas o de presentaciones inactivas); los positivos se rechazan.
- **Cadena de frío:** fuera de ventas y nuevas reservas; visible en inventario
  con `disponible_para_venta` = 0.

Detalle: `docs/01-alcance.md` §8.7.

### Pendiente
- Programación periódica de la expiración de reservas (Cloud Scheduler; intervalo PN-01.C.P1).
- Generación de alertas y publicador del outbox (fases siguientes).
- PN-09.P1 (venta bajo fórmula) y endpoint de desactivación de presentaciones.
- Valores de parámetros (zona horaria de la cadena, etc.): `docs/01-alcance.md` §8.5.
- PN-02.P1: catálogo y bloqueos restringidos provisionalmente al administrador.
