"""Tipos comunes de validación."""

from typing import Annotated

from pydantic import StringConstraints

TextoCorto = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
TextoLargo = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
