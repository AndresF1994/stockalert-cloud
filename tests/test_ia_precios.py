"""Comparador de precios con IA (Job ia_precios).

Gemini se sustituye por una función simulada: aquí se prueba lo que es
responsabilidad del código, no del modelo:
- validar la respuesta del modelo (formato, ids inexistentes, precios absurdos);
- comparar y decidir alertas con un umbral;
- seguir con las demás páginas si una falla;
- leer catálogo y precios de PostgreSQL real en una transacción de solo lectura.
"""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import PrecioCompetidor, PrecioVenta
from ia_precios.comparador import (
    Oferta,
    Presentacion,
    comparar,
    construir_prompt,
    diferencia_pct,
    resumen_mercado,
    validar_respuesta,
)
from ia_precios.main import a_csv, COLUMNAS_DETALLE, ejecutar, guardar_precios_competidores, leer_catalogo
from tests.conftest import Datos

CATALOGO = [Presentacion(1, "Acetaminofén · Tableta 500 mg x 10 500 mg", 4000),
            Presentacion(2, "Ibuprofeno · Tableta 400 mg x 10 400 mg", 6000),
            Presentacion(3, "Loratadina · Tableta 10 mg x 10 10 mg", None)]


def test_valida_la_respuesta_del_modelo():
    datos = {"productos": [
        {"nombre_en_pagina": "ACETAMINOFEN 500MG X10", "presentacion_id": 1, "precio_cop": 4200, "confianza": "alta"},
        {"nombre_en_pagina": "Acetaminofén x100", "presentacion_id": None, "precio_cop": 24500, "confianza": "alta"},
        {"nombre_en_pagina": "Inventado", "presentacion_id": 999, "precio_cop": 1000, "confianza": "media"},
        {"nombre_en_pagina": "Precio absurdo", "presentacion_id": 2, "precio_cop": 0, "confianza": "alta"},
        {"nombre_en_pagina": "Precio texto", "presentacion_id": 2, "precio_cop": "6000", "confianza": "alta"},
        {"nombre_en_pagina": "Booleano", "presentacion_id": True, "precio_cop": 5000, "confianza": "alta"},
        {"nombre_en_pagina": "", "presentacion_id": 2, "precio_cop": 5000, "confianza": "alta"},
        {"nombre_en_pagina": "Confianza rara", "presentacion_id": 2, "precio_cop": 5000, "confianza": "total"},
        "basura",
    ]}
    ofertas = validar_respuesta(datos, "comp", {1, 2, 3})
    assert [(o.nombre_en_pagina, o.presentacion_id, o.precio_cop, o.confianza) for o in ofertas] == [
        ("ACETAMINOFEN 500MG X10", 1, 4200, "alta"),
        ("Acetaminofén x100", None, 24500, "alta"),
        ("Inventado", None, 1000, "media"),        # id inexistente: sin pareja, nunca un id inventado
        ("Booleano", None, 5000, "alta"),
        ("Confianza rara", 2, 5000, "baja"),       # confianza desconocida: la más conservadora
    ]
    with pytest.raises(ValueError):
        validar_respuesta({"otra": []}, "comp", {1})


def test_compara_y_alerta_solo_sobre_el_umbral_y_con_confianza_suficiente():
    ofertas = [Oferta("a", "x", 1, 3500, "alta"),    # 4000 vs 3500 = +14,3 % → alerta
               Oferta("b", "x", 1, 3800, "alta"),    # +5,3 % → sin alerta
               Oferta("c", "x", 2, 5000, "baja"),    # +20 % pero confianza baja → sin alerta
               Oferta("d", "x", 3, 5100, "alta"),    # sin precio propio → sin diferencia
               Oferta("e", "x", None, 9900, "alta")]  # sin pareja → fuera del reporte
    filas = comparar(CATALOGO, ofertas, umbral_pct=10)
    assert [(f["competidor"], f["diferencia_pct"], f["alerta"]) for f in filas] == [
        ("a", 14.3, "SI"), ("b", 5.3, "NO"), ("c", 20.0, "NO"), ("d", None, "NO")]
    resumen = {r["presentacion_id"]: r for r in resumen_mercado(CATALOGO, filas)}
    assert (resumen[1]["minimo_mercado"], resumen[1]["promedio_mercado"], resumen[1]["alertas"]) == (3500, 3650, 1)
    assert diferencia_pct(4000, 5000) == -20.0
    assert a_csv(filas, COLUMNAS_DETALLE).splitlines()[0].startswith("presentacion_id,producto,nuestro_precio")


def test_una_pagina_fallida_no_detiene_las_demas():
    def modelo(prompt: str) -> object:
        if "rota" in prompt:
            raise RuntimeError("respuesta inválida")
        return {"productos": [{"nombre_en_pagina": "Ibu", "presentacion_id": 2, "precio_cop": 5000,
                               "confianza": "alta"}]}
    mensajes: list[str] = []
    filas, resumen, fallidas, _ofertas = ejecutar(
        CATALOGO, {"competidores/rota.html": "<html>", "competidores/buena.html": "<html>"}, modelo, 10,
        log=mensajes.append)
    assert fallidas == ["rota"] and [f["competidor"] for f in filas] == ["buena"]
    assert filas[0]["alerta"] == "SI" and any("ALERTA PRECIO" in m for m in mensajes)
    assert any("sin precio propio" in m for m in mensajes)


def test_el_prompt_incluye_catalogo_y_pagina():
    prompt = construir_prompt(CATALOGO, "comp", "<td>$ 3.900</td>")
    assert "id 1: Acetaminofén" in prompt and "<td>$ 3.900</td>" in prompt and "null" in prompt


def test_lee_catalogo_y_precios_de_postgresql(settings, factory, datos: Datos):
    with factory() as s, s.begin():
        s.add(PrecioVenta(presentacion_id=datos.acetaminofen, precio_cop=4000))
    catalogo = {p.id: p for p in leer_catalogo(settings.database_url)}
    assert catalogo[datos.acetaminofen].precio_cop == 4000
    assert catalogo[datos.ibuprofeno].precio_cop is None
    with factory() as s:
        assert s.scalar(select(PrecioVenta.precio_cop)) == 4000  # solo lectura: nada cambió


def test_guarda_y_actualiza_precios_de_competidores(settings, factory, datos: Datos):
    ofertas = [Oferta("farmademo", "ACE x10", datos.acetaminofen, 4200, "alta"),
               Oferta("botica", "IBU 400", datos.ibuprofeno, 6900, "media"),
               Oferta("botica", "Vitamina C", None, 9000, "alta")]  # sin emparejar: no se guarda
    assert guardar_precios_competidores(settings.database_url, ofertas) == 2
    # Segunda ejecución: actualiza el precio, sin duplicar filas.
    assert guardar_precios_competidores(settings.database_url,
                                        [Oferta("farmademo", "ACE x10", datos.acetaminofen, 3900, "alta")]) == 1
    with factory() as s:
        filas = {(f.presentacion_id, f.competidor): f.precio_cop for f in s.scalars(select(PrecioCompetidor))}
    assert filas == {(datos.acetaminofen, "farmademo"): 3900, (datos.ibuprofeno, "botica"): 6900}


def test_paginas_de_competidores_son_simuladas():
    paginas = sorted((Path(__file__).resolve().parent.parent / "ia_precios" / "competidores").glob("*.html"))
    assert len(paginas) == 3
    for pagina in paginas:
        assert "Página SIMULADA" in pagina.read_text(encoding="utf-8"), pagina.name
