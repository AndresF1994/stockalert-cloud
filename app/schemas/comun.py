"""Tipos comunes de validación."""

from typing import Annotated, Any

from pydantic import BaseModel, StringConstraints

TextoCorto = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
TextoLargo = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ErrorLeer(BaseModel):
    """Forma de los errores de dominio (`ErrorDominio.a_dict`), solo para OpenAPI."""

    codigo: str
    mensaje: str
    detalle: dict[str, Any]
