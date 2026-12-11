"""Autorización por rol y sede (PN-02 APROBADO).

- Administrador: global (todas las sedes).
- Operador: vinculado a exactamente una sede.
- El backend verifica rol y sede en cada petición.

PN-02.P1 (PENDIENTE): quién bloquea/desbloquea lotes y quién administra el
catálogo y los umbrales. Mientras no se decida, esas operaciones aplican la
opción MÁS RESTRICTIVA (solo administrador). Es una medida provisional, no una
regla aprobada; está concentrada en `exigir_admin_provisional`.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AsignacionRol, Usuario
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from app.services.errores import NoAutenticado, PermisoDenegado


@dataclass(frozen=True)
class Actor:
    usuario_id: int
    uid: str
    rol: str
    sede_id: int | None

    @property
    def es_admin(self) -> bool:
        return self.rol == ROL_ADMINISTRADOR

    @property
    def es_operador(self) -> bool:
        return self.rol == ROL_OPERADOR


def resolver_actor(session: Session, uid: str | None) -> Actor:
    if not uid:
        raise NoAutenticado("Falta la identidad del usuario.")
    fila = session.execute(
        select(Usuario, AsignacionRol)
        .join(AsignacionRol, AsignacionRol.usuario_id == Usuario.id)
        .where(Usuario.uid_externo == uid, Usuario.activo.is_(True))
    ).first()
    if fila is None:
        raise NoAutenticado("Usuario desconocido, inactivo o sin rol asignado.")
    usuario, asignacion = fila
    return Actor(
        usuario_id=usuario.id,
        uid=usuario.uid_externo,
        rol=asignacion.rol,
        sede_id=asignacion.sede_id,
    )


def exigir_operacion_en_sede(actor: Actor, sede_id: int) -> None:
    """Escritura sobre el inventario de una sede: administrador u operador de esa sede."""
    if actor.es_admin:
        return
    if actor.es_operador and actor.sede_id == sede_id:
        return
    raise PermisoDenegado(
        "El usuario no está autorizado para operar en esta sede.",
        detalle={"sede_id": sede_id},
    )


def exigir_lectura_sede(actor: Actor, sede_id: int) -> None:
    """Fase 3, C1 (APROBADO 2026-12-10): la información administrativa detallada
    de una sede (inventario por lote, movimientos y sugerencia FEFO) la consultan
    el administrador global y los operadores de ESA sede. Se evalúa antes de
    comprobar que la sede exista, para no revelar a un operador qué sedes ajenas
    existen. La disponibilidad comercial entre sedes (RF5) no usa esta regla."""
    if actor.es_admin:
        return
    if actor.es_operador and actor.sede_id == sede_id:
        return
    raise PermisoDenegado("El usuario no está autorizado para consultar la información de esta sede.")


def exigir_operador_de_sede(actor: Actor, sedes_permitidas: set[int], accion: str) -> None:
    """Reglas de reserva aprobadas (PN-01): la entrega y la cancelación las realiza
    un OPERADOR autorizado de la sede indicada por la regla. El detalle no
    incluye las sedes de la reserva: no se exponen a otras sedes (D5)."""
    if actor.es_operador and actor.sede_id in sedes_permitidas:
        return
    raise PermisoDenegado(f"Solo un operador de la sede autorizada puede {accion}.")


def exigir_operador_solicitante(actor: Actor) -> int:
    """D2 (APROBADO 2026-12-09, PN-01.D): solo un OPERADOR crea reservas, siempre
    desde su propia sede (la solicitante). El administrador no crea reservas.
    Devuelve la sede solicitante."""
    if actor.es_operador and actor.sede_id is not None:
        return actor.sede_id
    raise PermisoDenegado("Solo un operador de la sede solicitante puede crear reservas.")


def exigir_lectura_reserva(actor: Actor, sede_solicitante_id: int, sede_recogida_id: int) -> None:
    """D1 (APROBADO 2026-12-09): consultan una reserva el administrador y los
    operadores de la sede solicitante o de recogida. El detalle del error no
    revela las sedes de la reserva (D5: no exponer información de otras sedes)."""
    if actor.es_admin:
        return
    if actor.es_operador and actor.sede_id in (sede_solicitante_id, sede_recogida_id):
        return
    raise PermisoDenegado("El usuario no está autorizado para consultar esta reserva.")


def exigir_admin_global(actor: Actor, accion: str) -> None:
    """Operaciones reservadas al administrador global por una regla APROBADA
    (p. ej. umbrales de stock mínimo, PN-02.P1 aprobado 2026-12-10)."""
    if actor.es_admin:
        return
    raise PermisoDenegado(f"Solo el administrador global puede {accion}.")


def exigir_admin_provisional(actor: Actor, accion: str) -> None:
    """PN-02.P1 pendiente: restricción provisional a administrador."""
    if actor.es_admin:
        return
    raise PermisoDenegado(
        f"Solo el administrador puede {accion} (restricción provisional mientras "
        "PN-02.P1 está pendiente).",
    )
