-- StockAlert Cloud — rol PostgreSQL TEMPORAL para la carga demo (scripts.carga_demo).
--
-- [PROPUESTA] No forma parte de roles_produccion.sql: se aplica solo para la
-- carga autorizada y se retira después (docs/carga-demo-gcp.md). Lo ejecuta el
-- rol PROPIETARIO del esquema (el de las migraciones). Es idempotente.
--
-- Permisos mínimos que necesita la carga con --admin-uid (probado en
-- tests/test_carga_demo_admin_real.py, ejecutando la carga con este rol):
--   - leer las tablas que valida el diagnóstico (incluido el administrador);
--   - dar de alta sedes, catálogo, lotes, existencias, movimientos, el bloqueo
--     y el registro de auditoría;
--   - modificar solo cantidad_fisica, bloqueada y actualizada_en de existencia.
-- Sin INSERT en usuario ni asignacion_rol: la base impide crear usuarios dev-*.
-- Sin stock_minimo, reservas, alertas, sesiones ni outbox. Sin DELETE,
-- TRUNCATE, TRIGGER, REFERENCES ni DDL. Sin LOGIN: se concede a un usuario de
-- base de datos (IAM o con contraseña en Secret Manager), p. ej.:
--   GRANT stockalert_carga_demo TO "sa-carga-demo@PROYECTO.iam";
--
-- Retirada tras la carga (también idempotente):
--   REVOKE stockalert_carga_demo FROM <usuario>;
--   REVOKE ALL ON ALL TABLES IN SCHEMA public FROM stockalert_carga_demo;
--   REVOKE USAGE ON SCHEMA public FROM stockalert_carga_demo;
--   DROP ROLE stockalert_carga_demo;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'stockalert_carga_demo') THEN
        CREATE ROLE stockalert_carga_demo NOLOGIN NOINHERIT;
    END IF;
END
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM stockalert_carga_demo;
GRANT USAGE ON SCHEMA public TO stockalert_carga_demo;

GRANT SELECT ON
    sede, fabricante, medicamento, presentacion, lote, existencia,
    movimiento, movimiento_detalle, bloqueo_existencia, reserva,
    usuario, asignacion_rol
TO stockalert_carga_demo;

GRANT INSERT ON
    sede, fabricante, medicamento, presentacion, lote, existencia,
    movimiento, movimiento_detalle, bloqueo_existencia, operacion_auditoria
TO stockalert_carga_demo;

-- INSERT ... RETURNING id, registrado_en del registro de auditoría, sin leer su contenido.
GRANT SELECT (id, registrado_en) ON operacion_auditoria TO stockalert_carga_demo;

GRANT UPDATE (cantidad_fisica, bloqueada, actualizada_en) ON existencia TO stockalert_carga_demo;
