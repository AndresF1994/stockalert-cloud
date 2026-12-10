"""Entradas, salidas, ajustes, autorización, idempotencia y consultas vía API."""

import uuid

from sqlalchemy import func, select

from app.models import Existencia, Lote, Movimiento, OperacionAuditoria, OutboxEvento
from tests.conftest import Datos, cabeceras, crear_existencia, dias, leer_existencia


def clave() -> str:
    return uuid.uuid4().hex


def entrada(client, actor, sede_id, presentacion_id, fabricante_id, numero, vence, cantidad, idem=None):
    return client.post(
        f"/sedes/{sede_id}/entradas",
        headers=cabeceras(actor, idem or clave()),
        json={"lineas": [{"presentacion_id": presentacion_id, "fabricante_id": fabricante_id,
                          "numero_lote": numero, "fecha_vencimiento": vence.isoformat(), "cantidad": cantidad}]},
    )


def salida(client, actor, sede_id, lineas, idem=None):
    return client.post(f"/sedes/{sede_id}/salidas", headers=cabeceras(actor, idem or clave()),
                       json={"lineas": [{"lote_id": l, "cantidad": c} for l, c in lineas]})


def ajuste(client, actor, sede_id, lote_id, cantidad, motivo="CONTEO_FISICO", idem=None, **extra):
    return client.post(f"/sedes/{sede_id}/ajustes", headers=cabeceras(actor, idem or clave()),
                       json={"lote_id": lote_id, "cantidad": cantidad, "motivo_codigo": motivo, **extra})


def contar(factory, modelo, *condiciones) -> int:
    with factory() as session:
        return session.execute(select(func.count()).select_from(modelo).where(*condiciones)).scalar_one()


# ------------------------------------------------------------------ autenticación y permisos


def test_sin_identidad_responde_401(client, datos: Datos):
    assert client.get("/sedes").status_code == 401
    assert client.get("/sedes", headers={"X-Usuario-Uid": "desconocido"}).status_code == 401


def test_operador_no_puede_operar_en_otra_sede(client, datos: Datos, reloj):
    r = entrada(client, datos.op_norte, datos.centro, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), 5)
    assert r.status_code == 403
    assert r.json()["codigo"] == "PERMISO_DENEGADO"


def test_operador_no_consulta_inventario_de_otra_sede_y_admin_opera_en_todas(client, datos: Datos, reloj):
    # Fase 3, C1: el inventario detallado de otra sede ya no es visible para un operador.
    r = client.get(f"/sedes/{datos.sur}/inventario", headers=cabeceras(datos.op_centro))
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    r = entrada(client, datos.admin, datos.sur, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), 5)
    assert r.status_code == 201


def test_catalogo_restringido_provisionalmente_al_administrador(client, datos: Datos):
    r = client.post("/fabricantes", headers=cabeceras(datos.op_centro), json={"nombre": "Nuevo"})
    assert r.status_code == 403  # PN-02.P1 pendiente: opción más restrictiva
    r = client.post("/fabricantes", headers=cabeceras(datos.admin), json={"nombre": "Nuevo"})
    assert r.status_code == 201
    r = client.post("/medicamentos", headers=cabeceras(datos.admin),
                    json={"nombre": "Loratadina", "principio_activo": "Loratadina"})
    assert r.status_code == 201
    med_id = r.json()["id"]
    r = client.post("/presentaciones", headers=cabeceras(datos.admin),
                    json={"medicamento_id": med_id, "descripcion": "Tableta 10 mg x 10", "forma_farmaceutica": "Tableta",
                          "concentracion": "10 mg", "unidad": "caja"})
    assert r.status_code == 201
    assert client.get("/presentaciones", headers=cabeceras(datos.op_sur),
                      params={"medicamento_id": med_id}).json()[0]["descripcion"] == "Tableta 10 mg x 10"
    duplicado = client.post("/medicamentos", headers=cabeceras(datos.admin),
                            json={"nombre": "Loratadina", "principio_activo": "Loratadina"})
    assert duplicado.status_code == 409


# ------------------------------------------------------------------ entradas


def test_entrada_crea_lote_existencia_movimiento_auditoria_y_evento(client, factory, datos: Datos, reloj):
    r = entrada(client, datos.op_centro, datos.centro, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), 20)
    assert r.status_code == 201, r.text
    cuerpo = r.json()
    assert cuerpo["tipo"] == "ENTRADA" and cuerpo["detalles"][0]["fisica_resultante"] == 20
    lote_id = cuerpo["detalles"][0]["lote_id"]
    # Segunda entrada del mismo lote: suma sobre la misma existencia.
    r = entrada(client, datos.op_centro, datos.centro, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), 5)
    assert r.json()["detalles"][0]["fisica_resultante"] == 25
    assert contar(factory, Lote) == 1
    assert contar(factory, Movimiento) == 2
    assert contar(factory, OperacionAuditoria, OperacionAuditoria.operacion == "MOVIMIENTO_ENTRADA") == 2
    assert contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "INVENTARIO_ACTUALIZADO") == 2
    inventario = client.get(f"/sedes/{datos.centro}/inventario", headers=cabeceras(datos.op_centro)).json()
    assert [(e["lote_id"], e["cantidad_fisica"], e["estado"]) for e in inventario] == [(lote_id, 25, "VIGENTE")]


def test_entrada_rechaza_lote_vencido_y_control_especial(client, datos: Datos, reloj):
    vencido = entrada(client, datos.op_centro, datos.centro, datos.acetaminofen, datos.fab_alfa, "V1", dias(reloj, 0), 5)
    assert vencido.status_code == 422  # vence hoy => vencido desde las 00:00 (PN-06)
    especial = entrada(client, datos.op_centro, datos.centro, datos.clonazepam, datos.fab_alfa, "C1", dias(reloj, 90), 5)
    assert especial.status_code == 422 and "control especial" in especial.json()["mensaje"]


def test_entrada_rechaza_cantidades_no_positivas(client, datos: Datos, reloj):
    for cantidad in (0, -3):
        r = entrada(client, datos.op_centro, datos.centro, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), cantidad)
        assert r.status_code == 422


def test_lote_con_vencimiento_inconsistente_se_rechaza_y_queda_auditado(client, factory, datos: Datos, reloj):
    assert entrada(client, datos.op_centro, datos.centro, datos.acetaminofen, datos.fab_alfa, "L1",
                   dias(reloj, 90), 5).status_code == 201
    r = entrada(client, datos.op_norte, datos.norte, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 120), 5)
    assert r.status_code == 409 and r.json()["codigo"] == "LOTE_VENCIMIENTO_INCONSISTENTE"
    # El rechazo quedó registrado aunque la operación no se aplicó (PN-07).
    assert contar(factory, OperacionAuditoria,
                  OperacionAuditoria.operacion == "LOTE_VENCIMIENTO_INCONSISTENTE") == 1
    assert contar(factory, Existencia, Existencia.sede_id == datos.norte) == 0
    # Corrección solo por el administrador, auditada.
    lote_id = client.get("/lotes", headers=cabeceras(datos.op_centro)).json()[0]["id"]
    cuerpo = {"fecha_vencimiento": dias(reloj, 120).isoformat(), "motivo": "Error de digitación"}
    assert client.patch(f"/lotes/{lote_id}/vencimiento", headers=cabeceras(datos.op_centro), json=cuerpo).status_code == 403
    assert client.patch(f"/lotes/{lote_id}/vencimiento", headers=cabeceras(datos.admin), json=cuerpo).status_code == 200
    assert entrada(client, datos.op_norte, datos.norte, datos.acetaminofen, datos.fab_alfa, "L1",
                   dias(reloj, 120), 5).status_code == 201


def test_registro_de_lote_independiente_de_existencias(client, datos: Datos, reloj):
    cuerpo = {"presentacion_id": datos.ibuprofeno, "fabricante_id": datos.fab_beta, "numero": "IB-1",
              "fecha_vencimiento": dias(reloj, 50).isoformat()}
    assert client.post("/lotes", headers=cabeceras(datos.op_sur), json=cuerpo).status_code == 201
    assert client.post("/lotes", headers=cabeceras(datos.op_sur), json=cuerpo).status_code == 200
    cuerpo["fecha_vencimiento"] = dias(reloj, 60).isoformat()
    assert client.post("/lotes", headers=cabeceras(datos.op_sur), json=cuerpo).status_code == 409


# ------------------------------------------------------------------ salidas


def test_salida_descuenta_y_no_permite_negativos(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    assert salida(client, datos.op_centro, datos.centro, [(lote_id, 4)]).status_code == 201
    r = salida(client, datos.op_centro, datos.centro, [(lote_id, 7)])
    assert r.status_code == 422 and r.json()["detalle"]["disponible"] == 6
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 6


def test_salida_rechaza_lotes_vencidos_bloqueados_y_de_otra_sede(client, factory, datos: Datos, reloj):
    vencido, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="V1", vence=dias(reloj, -1), fisica=5)
    bloqueado, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                    fabricante_id=datos.fab_alfa, numero="B1", vence=dias(reloj, 90), fisica=5,
                                    bloqueada=True)
    del_norte, _ = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                    fabricante_id=datos.fab_alfa, numero="N1", vence=dias(reloj, 90), fisica=5)
    assert "vencido" in salida(client, datos.op_centro, datos.centro, [(vencido, 1)]).json()["mensaje"]
    assert "bloqueado" in salida(client, datos.op_centro, datos.centro, [(bloqueado, 1)]).json()["mensaje"]
    assert salida(client, datos.op_centro, datos.centro, [(del_norte, 1)]).status_code == 422


def test_salida_con_varias_lineas_es_atomica(client, factory, datos: Datos, reloj):
    """Si una línea falla, ninguna se aplica (rollback)."""
    bueno, existencia_buena = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                               fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    escaso, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.ibuprofeno,
                                 fabricante_id=datos.fab_alfa, numero="L2", vence=dias(reloj, 90), fisica=1)
    r = salida(client, datos.op_centro, datos.centro, [(bueno, 3), (escaso, 2)])
    assert r.status_code == 422
    assert leer_existencia(factory, existencia_buena).cantidad_fisica == 10
    assert contar(factory, Movimiento) == 0


# ------------------------------------------------------------------ ajustes


def test_ajustes_positivo_y_negativo_con_motivo(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    r = ajuste(client, datos.op_centro, datos.centro, lote_id, 3)
    assert r.status_code == 201 and r.json()["tipo"] == "AJUSTE_POSITIVO"
    r = ajuste(client, datos.op_centro, datos.centro, lote_id, -5, motivo="DANO_ROTURA")
    assert r.status_code == 201 and r.json()["tipo"] == "AJUSTE_NEGATIVO"
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 8
    assert ajuste(client, datos.op_centro, datos.centro, lote_id, -9).status_code == 422  # negativo
    assert ajuste(client, datos.op_centro, datos.centro, lote_id, 0).status_code == 422
    assert ajuste(client, datos.op_centro, datos.centro, lote_id, 1, motivo="INVENTADO").status_code == 422
    sin_observacion = ajuste(client, datos.op_centro, datos.centro, lote_id, 1, motivo="OTRO")
    assert sin_observacion.status_code == 422
    con_observacion = ajuste(client, datos.op_centro, datos.centro, lote_id, 1, motivo="OTRO", observacion="Hallazgo")
    assert con_observacion.status_code == 201


def test_ajuste_negativo_permitido_sobre_lote_vencido_para_destruccion(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="V1", vence=dias(reloj, -3), fisica=4)
    r = ajuste(client, datos.op_centro, datos.centro, lote_id, -4, motivo="VENCIMIENTO_DESTRUCCION")
    assert r.status_code == 201
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 0


# ------------------------------------------------------------------ idempotencia


def test_reintento_con_la_misma_clave_no_duplica(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    idem = clave()
    primera = salida(client, datos.op_centro, datos.centro, [(lote_id, 2)], idem=idem)
    segunda = salida(client, datos.op_centro, datos.centro, [(lote_id, 2)], idem=idem)
    assert primera.status_code == segunda.status_code == 201
    assert primera.json() == segunda.json()
    assert segunda.headers["Idempotent-Replayed"] == "true"
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 8
    assert contar(factory, Movimiento) == 1
    # Misma clave con otra petición => 422.
    distinta = salida(client, datos.op_centro, datos.centro, [(lote_id, 3)], idem=idem)
    assert distinta.status_code == 422 and distinta.json()["codigo"] == "IDEMPOTENCIA_INVALIDA"
    # Sin clave => 422.
    sin_clave = client.post(f"/sedes/{datos.centro}/salidas", headers=cabeceras(datos.op_centro),
                            json={"lineas": [{"lote_id": lote_id, "cantidad": 1}]})
    assert sin_clave.status_code == 422


def test_rechazo_sin_efectos_no_consume_la_clave(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=1)
    idem = clave()
    assert salida(client, datos.op_centro, datos.centro, [(lote_id, 2)], idem=idem).status_code == 422
    assert ajuste(client, datos.op_centro, datos.centro, lote_id, 5).status_code == 201
    # Tras reponer existencias, el mismo reintento ahora se procesa.
    assert salida(client, datos.op_centro, datos.centro, [(lote_id, 2)], idem=idem).status_code == 201
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 4


# ------------------------------------------------------------------ consultas


def test_existencias_independientes_y_disponibilidad_multisede(client, factory, datos: Datos, reloj):
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=10)
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=4)
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_beta,
                     numero="V9", vence=dias(reloj, -1), fisica=7)
    crear_existencia(factory, sede_id=datos.sur, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_beta,
                     numero="B9", vence=dias(reloj, 90), fisica=3, bloqueada=True)
    lote_centro = client.get(f"/sedes/{datos.centro}/inventario", headers=cabeceras(datos.op_centro)).json()[0]["lote_id"]
    salida(client, datos.op_centro, datos.centro, [(lote_centro, 6)])

    r = client.get("/disponibilidad", headers=cabeceras(datos.op_sur), params={"presentacion_id": datos.acetaminofen})
    por_sede = {s["sede_id"]: s for s in r.json()["sedes"]}
    assert len(por_sede) == 3
    assert por_sede[datos.centro]["disponible_para_venta"] == 4  # la salida en Centro no afecta a Norte
    assert por_sede[datos.norte]["disponible_para_venta"] == 4
    assert por_sede[datos.norte]["unidades_vencidas"] == 7
    assert por_sede[datos.sur]["disponible_para_venta"] == 0
    assert por_sede[datos.sur]["unidades_bloqueadas"] == 3

    estados = {e["numero_lote"]: e["estado"] for e in client.get(
        f"/sedes/{datos.norte}/inventario", headers=cabeceras(datos.op_norte)).json()}
    assert estados == {"L1": "VIGENTE", "V9": "VENCIDO"}


def test_disponibilidad_marca_control_especial_como_no_operable(client, datos: Datos):
    r = client.get("/disponibilidad", headers=cabeceras(datos.op_centro), params={"presentacion_id": datos.clonazepam})
    assert r.status_code == 200
    assert r.json()["operable"] is False and "PN-09" in r.json()["nota"]


def test_sugerencia_fefo_ordena_por_vencimiento_y_excluye_no_validos(client, factory, datos: Datos, reloj):
    tardio, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                 fabricante_id=datos.fab_alfa, numero="TARDE", vence=dias(reloj, 300), fisica=10)
    pronto, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                 fabricante_id=datos.fab_alfa, numero="PRONTO", vence=dias(reloj, 30), fisica=3)
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="VENCIDO", vence=dias(reloj, -1), fisica=50)
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="BLOQ", vence=dias(reloj, 10), fisica=50, bloqueada=True)
    r = client.get(f"/sedes/{datos.centro}/sugerencia-fefo", headers=cabeceras(datos.op_centro),
                   params={"presentacion_id": datos.acetaminofen, "cantidad": 5}).json()
    assert [(l["lote_id"], l["cantidad_sugerida"]) for l in r["lotes"]] == [(pronto, 3), (tardio, 2)]
    assert r["cantidad_cubierta"] == 5


def test_movimientos_por_sede(client, datos: Datos, reloj):
    entrada(client, datos.op_centro, datos.centro, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), 5)
    entrada(client, datos.op_norte, datos.norte, datos.acetaminofen, datos.fab_alfa, "L1", dias(reloj, 90), 5)
    # Fase 3, C1: los movimientos los consultan el operador de la sede y el administrador.
    for actor in (datos.op_centro, datos.admin):
        movimientos = client.get(f"/sedes/{datos.centro}/movimientos", headers=cabeceras(actor)).json()
        assert len(movimientos) == 1 and movimientos[0]["sede_id"] == datos.centro


def test_salud(client):
    assert client.get("/salud").json() == {"estado": "ok"}
