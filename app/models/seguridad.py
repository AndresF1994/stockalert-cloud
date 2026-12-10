"""Usuarios y asignación de rol y sede.

Identity Platform autentica: aquí solo se guarda el identificador externo (uid).
No existen columnas de contraseña ni de hash de contraseña.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, LargeBinary, String, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, marca_tiempo, pk_id

ROL_ADMINISTRADOR = "ADMINISTRADOR"
ROL_OPERADOR = "OPERADOR"


class Usuario(Base):
    __tablename__ = "usuario"

    id: Mapped[int] = pk_id()
    uid_externo: Mapped[str] = mapped_column(String(128), unique=True)
    nombre_visible: Mapped[str] = mapped_column(String(120))
    activo: Mapped[bool] = mapped_column(Boolean, server_default=true())
    creado_en: Mapped[datetime] = marca_tiempo()

    asignacion: Mapped["AsignacionRol | None"] = relationship(back_populates="usuario")

    __table_args__ = (CheckConstraint("btrim(uid_externo) <> ''", name="uid_no_vacio"),)


class AsignacionRol(Base):
    """PN-02 (APROBADO): administrador global (sin sede) u operador vinculado a
    exactamente una sede. Un único rol por usuario en el MVP."""

    __tablename__ = "asignacion_rol"

    id: Mapped[int] = pk_id()
    usuario_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="CASCADE"), unique=True
    )
    rol: Mapped[str] = mapped_column(String(20))
    sede_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT"), index=True
    )
    asignada_en: Mapped[datetime] = marca_tiempo()

    usuario: Mapped[Usuario] = relationship(back_populates="asignacion")

    __table_args__ = (
        CheckConstraint(f"rol IN ('{ROL_ADMINISTRADOR}', '{ROL_OPERADOR}')", name="rol_valido"),
        CheckConstraint(
            f"(rol = '{ROL_ADMINISTRADOR}' AND sede_id IS NULL) OR "
            f"(rol = '{ROL_OPERADOR}' AND sede_id IS NOT NULL)",
            name="sede_segun_rol",
        ),
    )


# Fase 3, C6: sesiones de servidor.
MOTIVOS_REVOCACION = ("CIERRE", "REVOCACION_INDIVIDUAL", "REVOCACION_TOTAL", "REEMPLAZADA", "ADMINISTRATIVA")


class Sesion(Base):
    """Sesión de servidor por dispositivo (C6). Nunca guarda el identificador de
    la cookie ni el token CSRF: solo su SHA-256. La vigencia (inactividad y
    duración máxima) se evalúa siempre con el reloj de PostgreSQL."""

    __tablename__ = "sesion"

    id: Mapped[int] = pk_id()
    usuario_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="CASCADE"), index=True
    )
    uid_externo: Mapped[str] = mapped_column(String(128))  # uid del ID token que creó la sesión
    hash_identificador: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    hash_csrf: Mapped[bytes] = mapped_column(LargeBinary)
    segundo_factor: Mapped[str] = mapped_column(String(10))
    autenticado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # auth_time del token
    creada_en: Mapped[datetime] = marca_tiempo()
    ultima_actividad_en: Mapped[datetime] = marca_tiempo()
    expira_en: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # duración máxima absoluta
    revocada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo_revocacion: Mapped[str | None] = mapped_column(String(30))
    dispositivo: Mapped[str | None] = mapped_column(String(200))

    __table_args__ = (
        CheckConstraint("octet_length(hash_identificador) = 32", name="hash_identificador_sha256"),
        CheckConstraint("octet_length(hash_csrf) = 32", name="hash_csrf_sha256"),
        CheckConstraint("segundo_factor = 'totp'", name="mfa_totp"),
        CheckConstraint("expira_en > creada_en", name="expiracion_posterior"),
        CheckConstraint("(revocada_en IS NULL) = (motivo_revocacion IS NULL)", name="revocacion_coherente"),
        CheckConstraint(
            "motivo_revocacion IS NULL OR motivo_revocacion IN ("
            + ", ".join(f"'{m}'" for m in MOTIVOS_REVOCACION) + ")",
            name="motivo_revocacion_valido",
        ),
    )
