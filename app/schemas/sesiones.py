"""Esquemas de sesiones de servidor (fase 3, C6). Nunca incluyen el
identificador de la sesión (cookie) ni sus hashes."""

from datetime import datetime

from pydantic import BaseModel


class SesionLeer(BaseModel):
    id: int
    creada_en: datetime
    ultima_actividad_en: datetime
    expira_en: datetime
    dispositivo: str | None
    actual: bool


class SesionCreadaLeer(BaseModel):
    csrf_token: str
    inactividad_maxima_segundos: int
    duracion_maxima_segundos: int
    sesion: SesionLeer


class SesionesRevocadasLeer(BaseModel):
    revocadas: int
