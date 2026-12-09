"""Reloj de negocio basado en la hora de la base de datos.

PN-01.C: las comprobaciones de tiempo usan el reloj de la base de datos.
PN-06: un lote está vencido desde las 00:00 de su fecha de vencimiento en la zona
horaria única de la cadena (valor configurable; PN-06.P1 pendiente).

La conversión de zona horaria se hace en Python (zoneinfo) para no depender de
la base de zonas horarias del servidor PostgreSQL.
"""

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Reloj:
    ahora: datetime  # instante de la BD (con zona horaria)
    zona: ZoneInfo

    @property
    def hoy(self) -> date:
        return self.fecha_local(self.ahora)

    def fecha_local(self, instante: datetime) -> date:
        return instante.astimezone(self.zona).date()

    def esta_vencido(self, fecha_vencimiento: date, en: datetime | None = None) -> bool:
        """Vencido si la fecha local del instante es >= fecha de vencimiento."""
        referencia = self.fecha_local(en) if en is not None else self.hoy
        return referencia >= fecha_vencimiento


def reloj_tras_bloqueo(session: Session, reloj: Reloj) -> Reloj:
    """Hora real de la BD (clock_timestamp) tras obtener los bloqueos. now() es la
    hora de INICIO de la transacción: si la operación esperó un bloqueo, una
    reserva pudo vencer durante la espera (PN-01.C)."""
    ahora = session.execute(select(func.clock_timestamp())).scalar_one()
    return Reloj(ahora=ahora, zona=reloj.zona)


def reloj_bd(session: Session, zona: str) -> Reloj:
    # now() es la hora de inicio de la transacción en PostgreSQL.
    ahora = session.execute(select(func.now())).scalar_one()
    return Reloj(ahora=ahora, zona=ZoneInfo(zona))
