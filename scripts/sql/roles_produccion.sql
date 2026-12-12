-- StockAlert Cloud — roles PostgreSQL de mínimo privilegio (fase 3, C10).
--
-- Lo ejecuta el rol PROPIETARIO del esquema (el que aplica las migraciones de
-- Alembic), después de `alembic upgrade head`. Es idempotente. No crea usuarios
-- con contraseña: en Cloud SQL se recomienda la autenticación IAM de base de
-- datos y conceder estos roles de grupo a los usuarios IAM de cada cuenta de
-- servicio, p. ej.:
--   GRANT stockalert_api   TO "sa-api-publica@PROYECTO.iam";
--   GRANT stockalert_admin TO "sa-admin-identidades@PROYECTO.iam";
--
-- Ningún rol de la aplicación puede ejecutar DDL, DELETE, TRUNCATE, TRIGGER
-- ni REFERENCES. Las tablas de trazabilidad (incluida operacion_auditoria)
-- solo admiten SELECT e INSERT; el trigger de inmutabilidad es una segunda
-- barrera. Probado en tests/test_roles_produccion.py.
-- Al añadir una tabla, actualizar este script (la prueba lo exige).

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'stockalert_api') THEN
        CREATE ROLE stockalert_api NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'stockalert_admin') THEN
        CREATE ROLE stockalert_admin NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'stockalert_publicador') THEN
        CREATE ROLE stockalert_publicador NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'stockalert_consumidor') THEN
        CREATE ROLE stockalert_consumidor NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'stockalert_ia_precios') THEN
        CREATE ROLE stockalert_ia_precios NOLOGIN NOINHERIT;
    END IF;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO stockalert_api, stockalert_admin, stockalert_publicador, stockalert_consumidor,
    stockalert_ia_precios;
REVOKE ALL ON ALL TABLES IN SCHEMA public
    FROM stockalert_api, stockalert_admin, stockalert_publicador, stockalert_consumidor, stockalert_ia_precios;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public
    FROM stockalert_api, stockalert_admin, stockalert_publicador, stockalert_consumidor, stockalert_ia_precios;

-- ------------------------------------------------------------ servicio público
-- Catálogos fijos, sedes e identidades: solo lectura.
GRANT SELECT ON tipo_movimiento, motivo_ajuste, sede, usuario, asignacion_rol TO stockalert_api;
-- Precios de la competencia: solo lectura (los escribe el Job de IA).
GRANT SELECT ON precio_competidor TO stockalert_api;
-- Tablas con estado: lectura, alta y modificación (nunca borrado).
GRANT SELECT, INSERT, UPDATE ON
    fabricante, medicamento, presentacion, lote, existencia, stock_minimo, alerta,
    reserva, reserva_asignacion, idempotencia, sesion, precio_venta
TO stockalert_api;
-- Trazabilidad y eventos: solo alta (append-only).
GRANT SELECT, INSERT ON
    movimiento, movimiento_detalle, bloqueo_existencia, reserva_historial,
    operacion_auditoria, outbox_evento
TO stockalert_api;

-- ------------------------------------------------------------ servicio privado de administración
-- Sin acceso a inventario, reservas ni catálogo.
GRANT SELECT ON sede TO stockalert_admin;
GRANT SELECT, INSERT, UPDATE ON usuario, asignacion_rol TO stockalert_admin;
GRANT SELECT, UPDATE ON sesion TO stockalert_admin;  -- validar y revocar, nunca crear
GRANT SELECT, INSERT ON operacion_auditoria TO stockalert_admin;

-- ------------------------------------------------------------ publicador del outbox (F4-2)
-- Solo lee el outbox y actualiza las columnas de estado de publicación; nunca
-- cambia el contenido del evento ni lo borra. Modalidad de ejecución: PT-03.
REVOKE UPDATE ON outbox_evento FROM stockalert_publicador;
GRANT SELECT ON outbox_evento TO stockalert_publicador;
GRANT UPDATE (publicado_en, intentos, siguiente_intento_en, ultimo_error) ON outbox_evento TO stockalert_publicador;

-- ------------------------------------------------------------ consumidor de eventos (F4-3)
-- Lee inventario y umbrales, abre y cierra alertas y registra los eventos
-- procesados (desduplicación). Nunca modifica inventario, reservas ni el outbox.
GRANT SELECT ON presentacion, lote, existencia, stock_minimo TO stockalert_consumidor;
GRANT SELECT, INSERT, UPDATE ON alerta TO stockalert_consumidor;
GRANT SELECT, INSERT ON evento_procesado TO stockalert_consumidor;

-- ------------------------------------------------------------ Job de IA de precios (ia_precios)
-- Lee el catálogo y los precios propios; guarda el último precio de cada
-- competidor. Nunca toca inventario, reservas, alertas ni precios propios.
GRANT SELECT ON medicamento, presentacion, precio_venta TO stockalert_ia_precios;
GRANT SELECT, INSERT, UPDATE ON precio_competidor TO stockalert_ia_precios;
