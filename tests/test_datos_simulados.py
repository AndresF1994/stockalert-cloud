"""La carga de datos simulados es idempotente y cubre los casos pedidos."""

from app.services.transaccion import ejecutar_transaccion
from scripts.cargar_datos_simulados import cargar


def test_carga_idempotente_con_casos_disponible_agotado_bloqueado_y_vencido(client, factory, settings, engine):
    primera = ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone))
    segunda = ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone))
    assert primera.creado and (primera.sedes, primera.lotes) == (3, 10)
    assert not segunda.creado

    # Fase 3, C1: solo el administrador consulta el inventario detallado de las tres sedes.
    h = {"X-Usuario-Uid": "dev-admin"}
    nombres = [s["nombre"] for s in client.get("/sedes", headers=h).json()]
    assert nombres == ["Droguería Centro", "Droguería Norte", "Droguería Sur"]

    estados = set()
    agotados = 0
    inventarios = {}
    for sede in client.get("/sedes", headers=h).json():
        filas = client.get(f"/sedes/{sede['id']}/inventario", headers=h, params={"incluir_agotados": True}).json()
        inventarios[sede["codigo"]] = {(f["numero_lote"], f["cantidad_fisica"]) for f in filas}
        estados |= {f["estado"] for f in filas}
        agotados += sum(1 for f in filas if f["cantidad_fisica"] == 0)
    assert {"VIGENTE", "VENCIDO", "BLOQUEADO"} <= estados
    assert agotados >= 2
    assert len({frozenset(v) for v in inventarios.values()}) == 3  # inventarios distintos por sede

    # Consulta administrativa SIN parámetros: incluye agotados (8 + 4 + 5 = 17 existencias).
    por_defecto = {s["codigo"]: len(client.get(f"/sedes/{s['id']}/inventario", headers=h).json())
                   for s in client.get("/sedes", headers=h).json()}
    assert por_defecto == {"CENTRO": 8, "NORTE": 4, "SUR": 5}
    sin_agotados = {s["codigo"]: len(client.get(f"/sedes/{s['id']}/inventario", headers=h,
                                                params={"incluir_agotados": False}).json())
                    for s in client.get("/sedes", headers=h).json()}
    assert sum(sin_agotados.values()) == 14

    # Usuarios simulados funcionales y sin contraseña: operador de Sur no opera en Centro.
    centro_id = next(s["id"] for s in client.get("/sedes", headers=h).json() if s["codigo"] == "CENTRO")
    r = client.post(f"/sedes/{centro_id}/salidas", headers={"X-Usuario-Uid": "dev-op-sur", "Idempotency-Key": "x" * 10},
                    json={"lineas": [{"lote_id": 1, "cantidad": 1}]})
    assert r.status_code == 403
