"""Ayudas compartidas por las pruebas de reservas y de concurrencia."""

from collections.abc import Callable
from typing import TypeVar

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.schemas.reservas import ReservaCrear, ReservaLeer
from app.services import reservas
from app.services.autorizacion import Actor
from app.services.reloj import Reloj, reloj_bd
from app.services.transaccion import ejecutar_transaccion

T = TypeVar("T")


def ejecutar(
    factory: sessionmaker[Session], settings: Settings, operacion: Callable[[Session, Reloj], T], reintentos: int = 1
) -> T:
    return ejecutar_transaccion(
        factory, lambda s: operacion(s, reloj_bd(s, settings.chain_timezone)), reintentos_interbloqueo=reintentos
    )


def reservar(
    factory, settings, actor: Actor, recogida: int, presentacion: int, cantidad: int,
    solicitante: int | None = None, reintentos: int = 1,
) -> ReservaLeer:
    datos = ReservaCrear(sede_recogida_id=recogida, presentacion_id=presentacion, cantidad=cantidad,
                         sede_solicitante_id=solicitante)
    return ejecutar(factory, settings,
                    lambda s, r: reservas.crear_reserva(s, actor, r, settings.reserva_vigencia_horas, datos),
                    reintentos=reintentos)


def forzar_vencimiento(factory, reserva_id: int) -> None:
    """Simula el paso de 25 horas desplazando creación y expiración al pasado."""
    with factory() as session, session.begin():
        session.execute(
            text("UPDATE reserva SET creada_en = creada_en - interval '25 hours', "
                 "expira_en = expira_en - interval '25 hours' WHERE id = :id"),
            {"id": reserva_id},
        )


def verificar_conciliacion(factory) -> None:
    """R guardado == suma de asignaciones de reservas ACTIVAS (riesgo de PT-02)."""
    with factory() as session:
        diferencias = session.execute(text("""
            SELECT e.id, e.cantidad_reservada, COALESCE(SUM(a.cantidad), 0) AS asignado
            FROM existencia e
            LEFT JOIN reserva_asignacion a ON a.existencia_id = e.id
                AND EXISTS (SELECT 1 FROM reserva r WHERE r.id = a.reserva_id AND r.estado = 'ACTIVA')
            GROUP BY e.id, e.cantidad_reservada
            HAVING e.cantidad_reservada <> COALESCE(SUM(a.cantidad), 0)
        """)).all()
        negativos = session.execute(text(
            "SELECT id FROM existencia WHERE cantidad_fisica < 0 OR cantidad_reservada < 0 "
            "OR cantidad_reservada > cantidad_fisica")).all()
    assert diferencias == [], f"Reservado desincronizado: {diferencias}"
    assert negativos == []
