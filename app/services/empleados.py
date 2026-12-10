"""Administración de empleados en PostgreSQL (fase 3, C9).

Solo lo usa el servicio PRIVADO de administración. Identity Platform se
gestiona aparte (`app/admin/identidades.py`); aquí solo se guardan el uid,
el nombre visible, el estado activo y la asignación de rol y sede (PN-02). No
se guardan correos, contraseñas ni datos de MFA.

Reglas:
- Solo el administrador global administra empleados (se comprueba aquí,
  además de en el servicio público).
- Nunca queda la cadena sin un administrador activo: no se degrada ni
  desactiva al último. Las operaciones sobre administradores se serializan con
  un bloqueo de aviso de transacción para que dos cambios concurrentes no
  dejen cero administradores.
- Un cambio de rol, una desactivación o una recuperación de TOTP revocan todas
  las sesiones del empleado (motivo ADMINISTRATIVA).
"""

from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import AsignacionRol, Sede, Usuario
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from app.services import sesiones
from app.services.autorizacion import Actor
from app.services.errores import Conflicto, NoEncontrado, PermisoDenegado, ReglaNegocio
from app.services.registro import auditar

_CLAVE_BLOQUEO_ADMINISTRADORES = 7_310_009  # pg_advisory_xact_lock


class UltimoAdministrador(Conflicto):
    codigo = "ULTIMO_ADMINISTRADOR"


class OperacionSobreSiMismo(Conflicto):
    codigo = "OPERACION_SOBRE_SI_MISMO"


@dataclass(frozen=True)
class EmpleadoDatos:
    id: int
    uid: str
    nombre_visible: str
    activo: bool
    rol: str | None
    sede_id: int | None


def exigir_admin_global(actor: Actor) -> None:
    if not actor.es_admin:
        raise PermisoDenegado("Solo el administrador global puede administrar empleados.")


def validar_asignacion(session: Session, rol: str, sede_id: int | None) -> None:
    if rol == ROL_ADMINISTRADOR:
        if sede_id is not None:
            raise ReglaNegocio("El administrador global no se vincula a una sede.")
        return
    if rol != ROL_OPERADOR:
        raise ReglaNegocio("Rol no válido.")
    if sede_id is None:
        raise ReglaNegocio("El operador debe vincularse a exactamente una sede.")
    if session.get(Sede, sede_id) is None:
        raise NoEncontrado("La sede no existe.", detalle={"sede_id": sede_id})


def _bloquear_administracion(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CLAVE_BLOQUEO_ADMINISTRADORES})


def _administradores_activos(session: Session) -> int:
    return session.scalar(
        select(func.count())
        .select_from(Usuario)
        .join(AsignacionRol, AsignacionRol.usuario_id == Usuario.id)
        .where(Usuario.activo.is_(True), AsignacionRol.rol == ROL_ADMINISTRADOR)
    ) or 0


def _empleado(session: Session, usuario_id: int) -> tuple[Usuario, AsignacionRol | None]:
    usuario = session.get(Usuario, usuario_id, with_for_update=True)
    if usuario is None:
        raise NoEncontrado("Empleado no encontrado.")
    asignacion = session.scalar(select(AsignacionRol).where(AsignacionRol.usuario_id == usuario_id))
    return usuario, asignacion


def _datos(usuario: Usuario, asignacion: AsignacionRol | None) -> EmpleadoDatos:
    return EmpleadoDatos(id=usuario.id, uid=usuario.uid_externo, nombre_visible=usuario.nombre_visible,
                         activo=usuario.activo, rol=asignacion.rol if asignacion else None,
                         sede_id=asignacion.sede_id if asignacion else None)


def _es_admin_activo(usuario: Usuario, asignacion: AsignacionRol | None) -> bool:
    return usuario.activo and asignacion is not None and asignacion.rol == ROL_ADMINISTRADOR


def listar(session: Session) -> list[EmpleadoDatos]:
    filas = session.execute(
        select(Usuario, AsignacionRol).outerjoin(AsignacionRol, AsignacionRol.usuario_id == Usuario.id)
        .order_by(Usuario.id)
    ).all()
    return [_datos(u, a) for u, a in filas]


def obtener(session: Session, usuario_id: int) -> EmpleadoDatos:
    return _datos(*_empleado(session, usuario_id))


def registrar(session: Session, actor: Actor, *, uid: str, nombre_visible: str, rol: str,
              sede_id: int | None) -> EmpleadoDatos:
    """Alta en PostgreSQL de una identidad recién creada en Identity Platform."""
    exigir_admin_global(actor)
    validar_asignacion(session, rol, sede_id)
    usuario = Usuario(uid_externo=uid, nombre_visible=nombre_visible)
    session.add(usuario)
    session.flush()
    asignacion = AsignacionRol(usuario_id=usuario.id, rol=rol, sede_id=sede_id)
    session.add(asignacion)
    session.flush()
    session.refresh(usuario)
    auditar(session, actor=actor, operacion="EMPLEADO_CREADO", entidad="usuario", entidad_id=usuario.id,
            sede_id=sede_id, detalle={"uid": uid, "rol": rol, "sede_id": sede_id})
    return _datos(usuario, asignacion)


def cambiar_asignacion(session: Session, actor: Actor, usuario_id: int, *, rol: str,
                       sede_id: int | None) -> EmpleadoDatos:
    exigir_admin_global(actor)
    validar_asignacion(session, rol, sede_id)
    _bloquear_administracion(session)
    usuario, asignacion = _empleado(session, usuario_id)
    anterior = {"rol": asignacion.rol if asignacion else None, "sede_id": asignacion.sede_id if asignacion else None}
    if _es_admin_activo(usuario, asignacion) and rol != ROL_ADMINISTRADOR and _administradores_activos(session) <= 1:
        raise UltimoAdministrador("No se puede retirar el rol al último administrador activo.")
    if asignacion is None:
        asignacion = AsignacionRol(usuario_id=usuario.id, rol=rol, sede_id=sede_id)
        session.add(asignacion)
    else:
        asignacion.rol, asignacion.sede_id = rol, sede_id
    session.flush()
    revocadas = sesiones.revocar_sesiones_de_usuario(session, usuario.id)
    auditar(session, actor=actor, operacion="EMPLEADO_ROL_CAMBIADO", entidad="usuario", entidad_id=usuario.id,
            sede_id=sede_id, detalle={"anterior": anterior, "nuevo": {"rol": rol, "sede_id": sede_id},
                                      "sesiones_revocadas": revocadas})
    return _datos(usuario, asignacion)


def cambiar_estado(session: Session, actor: Actor, usuario_id: int, *, activo: bool) -> EmpleadoDatos:
    exigir_admin_global(actor)
    _bloquear_administracion(session)
    usuario, asignacion = _empleado(session, usuario_id)
    revocadas = 0
    if not activo:
        if usuario.id == actor.usuario_id:
            raise OperacionSobreSiMismo("Un administrador no puede desactivarse a sí mismo.")
        if _es_admin_activo(usuario, asignacion) and _administradores_activos(session) <= 1:
            raise UltimoAdministrador("No se puede desactivar al último administrador activo.")
        revocadas = sesiones.revocar_sesiones_de_usuario(session, usuario.id)
    usuario.activo = activo
    session.flush()
    auditar(session, actor=actor, operacion="EMPLEADO_ACTIVADO" if activo else "EMPLEADO_DESACTIVADO",
            entidad="usuario", entidad_id=usuario.id, detalle={"uid": usuario.uid_externo,
                                                               "sesiones_revocadas": revocadas})
    return _datos(usuario, asignacion)


def iniciar_recuperacion_totp(session: Session, actor: Actor, usuario_id: int, *, metodo: str,
                              referencia: str) -> EmpleadoDatos:
    """Primer paso (PostgreSQL) de la recuperación de TOTP: lo ejecuta OTRO
    administrador tras verificar la identidad fuera de banda. Revoca todas las
    sesiones y deja constancia de la verificación. No concede acceso: el
    empleado deberá volver a inscribir TOTP para obtener una sesión."""
    exigir_admin_global(actor)
    usuario, asignacion = _empleado(session, usuario_id)
    if usuario.id == actor.usuario_id:
        raise OperacionSobreSiMismo("La recuperación de TOTP la realiza otro administrador.")
    if not usuario.activo:
        raise ReglaNegocio("El empleado está desactivado; actívelo antes de recuperar su TOTP.")
    revocadas = sesiones.revocar_sesiones_de_usuario(session, usuario.id)
    auditar(session, actor=actor, operacion="RECUPERACION_TOTP_INICIADA", entidad="usuario",
            entidad_id=usuario.id, detalle={"uid": usuario.uid_externo, "verificacion_metodo": metodo,
                                            "verificacion_referencia": referencia,
                                            "sesiones_revocadas": revocadas})
    return _datos(usuario, asignacion)
