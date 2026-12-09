"""Usuarios y asignación de rol y sede.

Identity Platform autentica: aquí solo se guarda el identificador externo (uid).
No existen columnas de contraseña ni de hash de contraseña.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, String, true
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
