"""Esquemas de administración de empleados (fase 3, C9)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.comun import TextoCorto

Correo = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254,
                                          pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
Rol = Literal["ADMINISTRADOR", "OPERADOR"]


class EmpleadoCrear(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Correo = Field(description="Correo de la cuenta en Identity Platform. No se guarda en PostgreSQL.")
    nombre_visible: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    rol: Rol
    sede_id: int | None = Field(default=None, gt=0, description="Obligatoria para OPERADOR; nula para ADMINISTRADOR.")


class AsignacionCambiar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rol: Rol
    sede_id: int | None = Field(default=None, gt=0)


class RecuperacionTotp(BaseModel):
    """Constancia de la verificación de identidad realizada fuera de banda."""

    model_config = ConfigDict(extra="forbid")

    metodo: Literal["PRESENCIAL", "VIDEOLLAMADA_CON_DOCUMENTO"]
    referencia: Annotated[TextoCorto, StringConstraints(max_length=120)] = Field(
        description="Referencia interna de la verificación (p. ej. número de acta). Sin datos personales.")


class EmpleadoLeer(BaseModel):
    id: int
    uid: str
    nombre_visible: str
    activo: bool
    rol: str | None
    sede_id: int | None
