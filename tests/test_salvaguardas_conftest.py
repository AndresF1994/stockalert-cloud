"""Salvaguardas de la base de pruebas, probadas de forma AISLADA.

Ninguna prueba de este módulo usa fixtures de base de datos ni abre conexiones:
se sustituyen psycopg.connect y sqlalchemy.create_engine por funciones que
fallan si alguien intenta conectarse. Las URLs usan servidores o puertos
inexistentes (puerto 1, dominio .invalid), nunca la conexión de desarrollo.
"""

import psycopg
import pytest
import sqlalchemy

from tests.conftest import resolver_url_de_pruebas, validar_url_de_pruebas

URL_VALIDA = "postgresql+psycopg://u:p@127.0.0.1:1/stockalert_test"


@pytest.fixture(autouse=True)
def sin_conexiones(monkeypatch):
    intentos = []

    def prohibido(*args, **kwargs):
        intentos.append((args, kwargs))
        raise AssertionError("La salvaguarda intentó conectarse a una base de datos")

    monkeypatch.setattr(psycopg, "connect", prohibido)
    monkeypatch.setattr(sqlalchemy, "create_engine", prohibido)
    yield
    assert intentos == []


@pytest.mark.parametrize("url, motivo", [
    ("postgresql+psycopg://u:p@127.0.0.1:1/stockalert", "_test"),             # nombre de desarrollo
    ("postgresql+psycopg://u:p@localhost:1/stockalert_dev", "_test"),          # sin sufijo _test
    ("postgresql+psycopg://u:p@10.255.255.1:1/stockalert_test", "local"),      # servidor remoto
    ("postgresql+psycopg://u:p@bd.ejemplo.invalid:1/stockalert_test", "local"),  # servidor remoto
    ("sqlite:///stockalert_test", "PostgreSQL"),                               # no es PostgreSQL
])
def test_rechaza_urls_que_no_son_de_pruebas(url, motivo):
    with pytest.raises(pytest.UsageError, match=motivo):
        validar_url_de_pruebas(url)


def test_acepta_base_local_de_pruebas():
    assert validar_url_de_pruebas(URL_VALIDA) == URL_VALIDA


def test_ci_sin_test_database_url_se_rechaza_sin_conectarse():
    with pytest.raises(pytest.UsageError, match="En CI se requiere TEST_DATABASE_URL"):
        resolver_url_de_pruebas({"CI": "true"})


def test_ci_con_url_insegura_se_rechaza():
    with pytest.raises(pytest.UsageError, match="_test"):
        resolver_url_de_pruebas({"CI": "true",
                                 "TEST_DATABASE_URL": "postgresql+psycopg://u:p@127.0.0.1:1/stockalert"})


def test_ci_con_url_de_pruebas_se_acepta():
    assert resolver_url_de_pruebas({"CI": "true", "TEST_DATABASE_URL": URL_VALIDA}) == URL_VALIDA


def test_fuera_de_ci_sin_url_usa_el_servidor_embebido():
    assert resolver_url_de_pruebas({}) is None
    assert resolver_url_de_pruebas({"CI": "false"}) is None
