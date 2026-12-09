"""Pruebas añadidas en la auditoría de la fase 1 (defectos reproducidos y corregidos)."""

import threading
from collections import Counter

import pytest
from sqlalchemy import func, select, text

from app.core.config import Settings
from app.db.session import crear_engine, crear_session_factory
from app.models import Existencia, Lote, Movimiento, OutboxEvento, OperacionAuditoria, Reserva
from app.schemas.inventario import AjusteCrear, EntradaCrear, LineaEntrada
from app.services import inventario, reservas
from tests.ayudas_reservas import ejecutar, forzar_vencimiento, reservar, verificar_conciliacion
from tests.conftest import Datos, crear_existencia, dias, leer_existencia
from tests.test_concurrencia import clasificar, en_paralelo


def _contar(factory, modelo, *where) -> int:
    with factory() as s:
        return s.execute(select(func.count()).select_from(modelo).where(*where)).scalar_one()


# ------------------------------------------------- creación simultánea de existencias


@pytest.mark.concurrencia
def test_entradas_simultaneas_de_un_lote_nuevo_no_duplican_lote_ni_existencia(factory, settings, datos: Datos, reloj):
    linea = LineaEntrada(presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa, numero_lote="NUEVO",
                         fecha_vencimiento=dias(reloj, 90), cantidad=2)
    cuerpo = EntradaCrear(lineas=[linea])
    resultados = en_paralelo(12, lambda _i: ejecutar(
        factory, settings, lambda s, r: inventario.registrar_entrada(s, datos.op_centro, r, datos.centro, cuerpo),
        reintentos=0))
    assert clasificar(resultados) == Counter({"OK": 12})
    assert _contar(factory, Lote) == 1
    assert _contar(factory, Existencia) == 1
    with factory() as s:
        assert s.execute(select(Existencia.cantidad_fisica)).scalar_one() == 24


@pytest.mark.concurrencia
def test_entradas_con_lotes_nuevos_en_orden_opuesto_no_se_interbloquean(factory, settings, datos: Datos, reloj):
    """Sin reintentos: la creación de lotes y existencias sigue un orden determinista."""
    def linea(numero, presentacion):
        return LineaEntrada(presentacion_id=presentacion, fabricante_id=datos.fab_alfa, numero_lote=numero,
                            fecha_vencimiento=dias(reloj, 90), cantidad=1)

    a, b = linea("ZZ-9", datos.acetaminofen), linea("AA-1", datos.ibuprofeno)

    def tarea(i):
        cuerpo = EntradaCrear(lineas=[a, b] if i % 2 == 0 else [b, a])
        return ejecutar(factory, settings,
                        lambda s, r: inventario.registrar_entrada(s, datos.op_centro, r, datos.centro, cuerpo),
                        reintentos=0)

    resultados = en_paralelo(16, tarea)
    assert clasificar(resultados) == Counter({"OK": 16})
    assert _contar(factory, Existencia) == 2


# ------------------------------------------------- reservas en varios lotes


def _reserva_en_dos_lotes(factory, settings, datos, reloj):
    l1, e1 = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 30), fisica=3)
    l2, e2 = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                              fabricante_id=datos.fab_alfa, numero="L2", vence=dias(reloj, 60), fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 5)
    assert sorted(a.existencia_id for a in reserva.asignaciones) == [e1, e2]
    return reserva, (l1, e1), (l2, e2)


@pytest.mark.parametrize("cierre", ["cancelar", "expirar", "ajuste"])
def test_cierre_de_reserva_multilote_libera_todas_sus_asignaciones(cierre, factory, settings, datos: Datos, reloj):
    reserva, (l1, e1), (_l2, e2) = _reserva_en_dos_lotes(factory, settings, datos, reloj)
    if cierre == "cancelar":
        ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_norte, r, reserva.id))
    elif cierre == "expirar":
        forzar_vencimiento(factory, reserva.id)
        assert reservas.expirar_reservas_vencidas(factory, settings.chain_timezone) == 1
    else:
        ajuste = AjusteCrear(lote_id=l1, cantidad=-1, motivo_codigo="DANO_ROTURA", reservas_a_cancelar=[reserva.id])
        ejecutar(factory, settings, lambda s, r: inventario.registrar_ajuste(s, datos.op_norte, r, datos.norte, ajuste))
    assert leer_existencia(factory, e1).cantidad_reservada == 0
    assert leer_existencia(factory, e2).cantidad_reservada == 0
    verificar_conciliacion(factory)


def test_rechazo_con_expiracion_confirma_solo_la_expiracion(client, factory, settings, datos: Datos, reloj):
    """Movimientos/auditoría/outbox ante un rechazo que confirma cambios: se
    persisten la expiración y sus eventos, nunca el movimiento rechazado."""
    reserva, (l1, _), _ = _reserva_en_dos_lotes(factory, settings, datos, reloj)
    forzar_vencimiento(factory, reserva.id)
    eventos_antes = _contar(factory, OutboxEvento)
    r = client.post(f"/sedes/{datos.norte}/ajustes",
                    headers={"X-Usuario-Uid": datos.op_norte.uid, "Idempotency-Key": "auditoria-01"},
                    json={"lote_id": l1, "cantidad": -1, "motivo_codigo": "DANO_ROTURA",
                          "reservas_a_cancelar": [reserva.id]})
    assert r.status_code == 409
    assert _contar(factory, Movimiento) == 0
    assert _contar(factory, OutboxEvento) == eventos_antes + 1  # solo RESERVA_EXPIRADA
    assert _contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "INVENTARIO_ACTUALIZADO") == 0
    assert _contar(factory, OperacionAuditoria, OperacionAuditoria.operacion == "RESERVA_EXPIRADA") == 1
    verificar_conciliacion(factory)


# ------------------------------------------------- tarea de expiración


def test_tarea_de_expiracion_continua_si_una_reserva_esta_ocupada(factory, settings, datos: Datos, reloj):
    """Un bloqueo retenido sobre una reserva no debe impedir expirar las demás."""
    reserva_a, (_, e1), _ = _reserva_en_dos_lotes(factory, settings, datos, reloj)
    _, e3 = crear_existencia(factory, sede_id=datos.sur, presentacion_id=datos.ibuprofeno,
                             fabricante_id=datos.fab_beta, numero="S1", vence=dias(reloj, 90), fisica=5)
    reserva_b = reservar(factory, settings, datos.op_centro, datos.sur, datos.ibuprofeno, 2)
    forzar_vencimiento(factory, reserva_a.id)
    forzar_vencimiento(factory, reserva_b.id)

    rapida = Settings(database_url=settings.database_url, chain_timezone=settings.chain_timezone,
                      environment="test", lock_timeout_ms=300)
    motor = crear_engine(rapida)
    try:
        with factory() as retenedora:
            retenedora.execute(text("SELECT 1 FROM existencia WHERE id = :id FOR UPDATE"), {"id": e1})
            expiradas = reservas.expirar_reservas_vencidas(crear_session_factory(motor), settings.chain_timezone)
            retenedora.rollback()
    finally:
        motor.dispose()
    assert expiradas == 1
    with factory() as s:
        assert s.get_one(Reserva, reserva_a.id).estado == "ACTIVA"  # se reintentará en la próxima ejecución
        assert s.get_one(Reserva, reserva_b.id).estado == "EXPIRADA"
    assert reservas.expirar_reservas_vencidas(factory, settings.chain_timezone) == 1
    verificar_conciliacion(factory)


# ------------------------------------------------- autenticación simulada


def test_auth_dev_prohibida_en_nube_y_en_cloud_run(settings, monkeypatch):
    base = {"database_url": settings.database_url, "chain_timezone": settings.chain_timezone}
    with pytest.raises(ValueError, match="AUTH_MODE=dev"):
        Settings(**base, environment="cloud")
    # Aunque ENVIRONMENT quede con su valor por defecto, Cloud Run define K_SERVICE.
    monkeypatch.setenv("K_SERVICE", "stockalert-api")
    with pytest.raises(ValueError, match="AUTH_MODE=dev"):
        Settings(**base)


# ------------------------------------------------- conexiones por petición


def test_escritura_usa_una_sola_conexion_del_pool(client, factory, datos: Datos, reloj, monkeypatch):
    """La petición no debe retener una conexión mientras la escritura usa otra:
    con carga concurrente eso agota el pool."""
    lote_id, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    observadas = []
    original = inventario.registrar_salida

    def espia(session, *args, **kwargs):
        observadas.append(client.app.state.engine.pool.checkedout())
        return original(session, *args, **kwargs)

    monkeypatch.setattr(inventario, "registrar_salida", espia)
    r = client.post(f"/sedes/{datos.centro}/salidas",
                    headers={"X-Usuario-Uid": datos.op_centro.uid, "Idempotency-Key": "pool-0001"},
                    json={"lineas": [{"lote_id": lote_id, "cantidad": 1}]})
    assert r.status_code == 201
    assert observadas == [1]


# ------------------------------------------------- OpenAPI


def test_documentacion_openapi(client):
    esquema = client.get("/openapi.json").json()
    rutas = set(esquema["paths"])
    for ruta in ["/salud", "/sedes", "/sedes/{sede_id}/inventario", "/sedes/{sede_id}/entradas",
                 "/sedes/{sede_id}/salidas", "/sedes/{sede_id}/ajustes", "/disponibilidad", "/lotes",
                 "/presentaciones", "/medicamentos", "/fabricantes"]:
        assert ruta in rutas, ruta
    parametros = {p["name"] for p in esquema["paths"]["/sedes/{sede_id}/salidas"]["post"]["parameters"]}
    assert {"Idempotency-Key", "X-Usuario-Uid"} <= parametros
    assert client.get("/docs").status_code == 200


def test_documentacion_openapi_de_reservas(client):
    """Fase 2: rutas de reservas y esquemas de respuesta reales, también donde
    la ruta devuelve un JSONResponse (escrituras idempotentes)."""
    paths = client.get("/openapi.json").json()["paths"]

    def esquema(ruta, metodo, codigo):
        return paths[ruta][metodo]["responses"][codigo]["content"]["application/json"]["schema"]["$ref"]

    assert esquema("/reservas", "post", "201").endswith("/ReservaLeer")
    assert esquema("/reservas/{reserva_id}", "get", "200").endswith("/ReservaConsultaLeer")
    assert esquema("/reservas/codigo/{codigo}", "get", "200").endswith("/ReservaConsultaLeer")
    assert esquema("/reservas/{reserva_id}/entrega", "post", "200").endswith("/ReservaEntregadaLeer")
    assert esquema("/reservas/{reserva_id}/cancelacion", "post", "200").endswith("/ReservaLeer")
    for ruta in ["/reservas", "/reservas/{reserva_id}/entrega", "/reservas/{reserva_id}/cancelacion"]:
        operacion = paths[ruta]["post"]
        assert {"Idempotency-Key", "X-Usuario-Uid"} <= {p["name"] for p in operacion["parameters"]}
        assert {"401", "403", "409", "422"} <= set(operacion["responses"])
        assert esquema(ruta, "post", "409").endswith("/ErrorLeer")
        formatos_422 = operacion["responses"]["422"]["content"]["application/json"]["schema"]["anyOf"]
        assert {f["$ref"].rsplit("/", 1)[-1] for f in formatos_422} == {"ErrorLeer", "HTTPValidationError"}
    componentes = client.get("/openapi.json").json()["components"]["schemas"]
    assert {"ErrorLeer", "HTTPValidationError", "ReservaEntregadaLeer"} <= set(componentes)
    assert "vencida" in componentes["ReservaConsultaLeer"]["required"]
    for ruta in ["/reservas/{reserva_id}", "/reservas/codigo/{codigo}"]:
        assert {"200", "401", "403", "404"} <= set(paths[ruta]["get"]["responses"])
        assert "201" not in paths[ruta]["get"]["responses"]


# ------------------------------------------------- reloj tras la espera de bloqueos


@pytest.mark.concurrencia
def test_reserva_que_vence_mientras_espera_un_bloqueo_no_se_entrega(factory, settings, datos: Datos, reloj):
    """now() es la hora de inicio de la transacción: la vigencia debe evaluarse
    con la hora real después de obtener los bloqueos."""
    from app.services.errores import ReservaExpirada

    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)
    with factory() as retenedora:
        retenedora.execute(text("SELECT 1 FROM existencia WHERE id = :id FOR UPDATE"), {"id": existencia_id})
        retenedora.execute(text("UPDATE reserva SET expira_en = clock_timestamp() + interval '1 second' "
                                "WHERE id = :id"), {"id": reserva.id})
        resultado = {}

        def entregar():
            try:
                resultado["ok"] = ejecutar(factory, settings,
                                           lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id))
            except Exception as error:
                resultado["error"] = error

        hilo = threading.Thread(target=entregar)
        hilo.start()
        retenedora.execute(text("SELECT pg_sleep(2)"))
        retenedora.commit()
    hilo.join(30)
    assert isinstance(resultado.get("error"), ReservaExpirada), resultado
    with factory() as s:
        assert s.get_one(Reserva, reserva.id).estado == "EXPIRADA"
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 5
    verificar_conciliacion(factory)
