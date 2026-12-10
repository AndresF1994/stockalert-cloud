"""Sesiones de servidor revocables (fase 3, C6).

- Una sesión por inicio de sesión y dispositivo; independientes entre sí.
- El identificador (cookie) y el token CSRF son secretos aleatorios de 256 bits
  (`secrets`). En PostgreSQL solo se guarda su SHA-256: una copia de la base de
  datos no permite usar ninguna sesión.
- Vigencia comprobada SIEMPRE en el servidor con el reloj de PostgreSQL
  (`clock_timestamp()`): inactividad máxima de 15 minutos (APROBADO) y duración
  máxima absoluta (provisional).
- Sin renovación silenciosa: la validación es un único UPDATE condicional que
  solo actualiza la actividad si la sesión sigue vigente y no revocada. Una
  sesión vencida no vuelve a ser válida; se necesita un nuevo inicio de sesión
  con ID token reciente y MFA TOTP.
- Concurrencia: el UPDATE bloquea la fila. Una revocación concurrente ya
  confirmada se respeta (READ COMMITTED reevalúa la condición tras la espera).
"""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import Sesion
from app.services.autorizacion import Actor, resolver_actor
from app.services.errores import NoAutenticado, NoEncontrado, PermisoDenegado
from app.services.registro import auditar

INACTIVIDAD_MAXIMA = timedelta(minutes=15)  # APROBADO (decisión 5 de la fase 3)
DURACION_MAXIMA = timedelta(hours=12)  # PROVISIONAL: duración absoluta de una sesión
ANTIGUEDAD_MAXIMA_AUTENTICACION = timedelta(minutes=5)  # auth_time del ID token al crear la sesión
BYTES_SECRETO = 32
LONGITUD_DISPOSITIVO = 200
# token_urlsafe(32): 43 caracteres base64url sin relleno.
_PATRON_SECRETO = re.compile(r"^[A-Za-z0-9_-]{43}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SesionInvalida(NoAutenticado):
    """401 genérico: sesión ausente, mal formada, desconocida, vencida o
    revocada. No distingue entre esos casos."""

    codigo = "SESION_INVALIDA"

    def __init__(self, mensaje: str = "Sesión ausente, vencida o revocada. Inicie sesión de nuevo.") -> None:
        super().__init__(mensaje)


class CsrfInvalido(PermisoDenegado):
    codigo = "CSRF_INVALIDO"

    def __init__(self, mensaje: str = "Falta el token CSRF o no corresponde a la sesión.") -> None:
        super().__init__(mensaje)
        # Para auditar el rechazo (C7); nunca se devuelven al cliente.
        self.usuario_id: int | None = None
        self.sesion_id: int | None = None


class AutenticacionRecienteRequerida(NoAutenticado):
    """401: el ID token es válido, pero el inicio de sesión (auth_time) no es
    reciente. Una sesión solo se crea tras autenticarse de nuevo."""

    codigo = "AUTENTICACION_RECIENTE_REQUERIDA"

    def __init__(self) -> None:
        super().__init__("Se requiere un inicio de sesión reciente para crear la sesión.")
        self.cabeceras = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


@dataclass(frozen=True)
class SesionNueva:
    sesion: Sesion
    secreto: str  # valor de la cookie; nunca se persiste
    csrf: str  # token CSRF; nunca se persiste


def _hash(valor: str) -> bytes:
    return hashlib.sha256(valor.encode("ascii")).digest()


def secreto_bien_formado(valor: object) -> bool:
    return isinstance(valor, str) and _PATRON_SECRETO.fullmatch(valor) is not None


def _dispositivo(valor: str | None) -> str | None:
    """Etiqueta descriptiva (User-Agent) para que el usuario reconozca sus
    sesiones. No interviene en ninguna decisión de seguridad."""
    if not valor:
        return None
    limpio = _CONTROL.sub("", valor).strip()[:LONGITUD_DISPOSITIVO]
    return limpio or None


def _vigente(ahora):  # type: ignore[no-untyped-def]
    return (
        Sesion.revocada_en.is_(None),
        Sesion.ultima_actividad_en > ahora - INACTIVIDAD_MAXIMA,
        Sesion.expira_en > ahora,
    )


def crear_sesion(
    session: Session,
    *,
    uid: str,
    autenticado_en: datetime | None,
    segundo_factor: str,
    dispositivo: str | None,
    secreto_anterior: str | None,
) -> tuple[Actor, SesionNueva]:
    """Crea una sesión para un uid YA verificado criptográficamente y con MFA
    TOTP comprobado. Exige autenticación reciente y usuario activo con rol."""
    ahora = session.execute(select(func.clock_timestamp())).scalar_one()
    if autenticado_en is None or ahora - autenticado_en > ANTIGUEDAD_MAXIMA_AUTENTICACION:
        raise AutenticacionRecienteRequerida()
    actor = resolver_actor(session, uid)
    reemplazadas = 0
    if secreto_bien_formado(secreto_anterior):
        # Un nuevo inicio de sesión en el mismo navegador sustituye la sesión anterior.
        reemplazadas = session.execute(
            update(Sesion)
            .where(Sesion.hash_identificador == _hash(secreto_anterior), Sesion.revocada_en.is_(None))  # type: ignore[arg-type]
            .values(revocada_en=func.clock_timestamp(), motivo_revocacion="REEMPLAZADA")
            .execution_options(synchronize_session=False)
        ).rowcount  # type: ignore[attr-defined]
    secreto, csrf = secrets.token_urlsafe(BYTES_SECRETO), secrets.token_urlsafe(BYTES_SECRETO)
    sesion = Sesion(
        usuario_id=actor.usuario_id,
        uid_externo=actor.uid,
        hash_identificador=_hash(secreto),
        hash_csrf=_hash(csrf),
        segundo_factor=segundo_factor,
        autenticado_en=autenticado_en,
        expira_en=ahora + DURACION_MAXIMA,
        dispositivo=_dispositivo(dispositivo),
    )
    session.add(sesion)
    session.flush()
    session.refresh(sesion)
    auditar(session, actor=actor, operacion="SESION_CREADA", entidad="sesion", entidad_id=sesion.id,
            sede_id=actor.sede_id, detalle={"segundo_factor": segundo_factor,
                                            "reemplaza_sesion_anterior": bool(reemplazadas)})
    return actor, SesionNueva(sesion=sesion, secreto=secreto, csrf=csrf)


def validar_sesion(
    session: Session, secreto: str | None, *, exigir_csrf: bool, csrf: str | None
) -> tuple[Actor, int]:
    """Valida la sesión y registra la actividad en un único UPDATE condicional.
    Debe ejecutarse dentro de una transacción: si después falla el CSRF o el
    usuario, la actividad no se registra (rollback)."""
    if not secreto_bien_formado(secreto):
        raise SesionInvalida()
    ahora = func.clock_timestamp()
    fila = session.execute(
        update(Sesion)
        .where(Sesion.hash_identificador == _hash(secreto), *_vigente(ahora))  # type: ignore[arg-type]
        .values(ultima_actividad_en=ahora)
        .returning(Sesion.id, Sesion.usuario_id, Sesion.uid_externo, Sesion.hash_csrf)
        .execution_options(synchronize_session=False)
    ).first()
    if fila is None:
        raise SesionInvalida()
    if exigir_csrf and not (secreto_bien_formado(csrf) and hmac.compare_digest(_hash(csrf), fila.hash_csrf)):  # type: ignore[arg-type]
        error = CsrfInvalido()
        error.usuario_id, error.sesion_id = fila.usuario_id, fila.id
        raise error
    # Usuario activo con rol en CADA petición; la sesión sigue ligada al uid del token.
    actor = resolver_actor(session, fila.uid_externo)
    if actor.usuario_id != fila.usuario_id:
        raise SesionInvalida()
    return actor, fila.id


def listar_sesiones(session: Session, actor: Actor) -> list[Sesion]:
    return list(
        session.scalars(
            select(Sesion)
            .where(Sesion.usuario_id == actor.usuario_id, *_vigente(func.clock_timestamp()))
            .order_by(Sesion.id)
        )
    )


def revocar_sesion(session: Session, actor: Actor, sesion_id: int, *, motivo: str) -> None:
    """Revoca una sesión del propio usuario. 404 si no es suya o ya no está
    activa (no revela sesiones ajenas)."""
    resultado = session.execute(
        update(Sesion)
        .where(Sesion.id == sesion_id, Sesion.usuario_id == actor.usuario_id, Sesion.revocada_en.is_(None))
        .values(revocada_en=func.clock_timestamp(), motivo_revocacion=motivo)
        .execution_options(synchronize_session=False)
    )
    if resultado.rowcount == 0:  # type: ignore[attr-defined]
        raise NoEncontrado("Sesión no encontrada.")
    auditar(session, actor=actor, operacion="SESION_CERRADA" if motivo == "CIERRE" else "SESION_REVOCADA",
            entidad="sesion", entidad_id=sesion_id, sede_id=actor.sede_id, detalle={"motivo": motivo})


def revocar_sesiones_de_usuario(session: Session, usuario_id: int) -> int:
    """C9: revocación ADMINISTRATIVA (cambio de rol, desactivación,
    recuperación de TOTP). La audita la operación que la provoca."""
    resultado = session.execute(
        update(Sesion)
        .where(Sesion.usuario_id == usuario_id, Sesion.revocada_en.is_(None))
        .values(revocada_en=func.clock_timestamp(), motivo_revocacion="ADMINISTRATIVA")
        .execution_options(synchronize_session=False)
    )
    return int(resultado.rowcount)  # type: ignore[attr-defined]


def revocar_todas(session: Session, actor: Actor) -> int:
    resultado = session.execute(
        update(Sesion)
        .where(Sesion.usuario_id == actor.usuario_id, Sesion.revocada_en.is_(None))
        .values(revocada_en=func.clock_timestamp(), motivo_revocacion="REVOCACION_TOTAL")
        .execution_options(synchronize_session=False)
    )
    revocadas = int(resultado.rowcount)  # type: ignore[attr-defined]
    auditar(session, actor=actor, operacion="SESIONES_REVOCADAS", entidad="usuario", entidad_id=actor.usuario_id,
            sede_id=actor.sede_id, detalle={"motivo": "REVOCACION_TOTAL", "revocadas": revocadas})
    return revocadas
