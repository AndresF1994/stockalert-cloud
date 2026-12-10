"""Verificadores de ID tokens SOLO PARA PRUEBAS (fase 3, C3).

Viven en tests/, que no se copia a la imagen de la API (Dockerfile), y se
inyectan explícitamente con `create_app(..., verificador=...)`. Declaran
`es_simulado = True`, por lo que la aplicación los rechaza fuera de
ENVIRONMENT=test o dentro de Cloud Run.

No decodifican ni interpretan tokens: solo reconocen cadenas opacas registradas
de antemano por cada prueba.
"""

from collections.abc import Mapping

from app.core.seguridad import IdentidadVerificada, TokenRechazado


class VerificadorSimulado:
    es_simulado = True

    def __init__(self, identidades: Mapping[str, IdentidadVerificada]) -> None:
        self._identidades = dict(identidades)
        self.tokens_recibidos: list[str] = []

    def verificar(self, token: str) -> IdentidadVerificada:
        self.tokens_recibidos.append(token)
        identidad = self._identidades.get(token)
        if identidad is None:
            raise TokenRechazado("token no reconocido por el verificador simulado")
        return identidad


class VerificadorConFalloInterno:
    """Simula un fallo inesperado del verificador cuyo mensaje incluye el token,
    para comprobar que ni la respuesta ni los registros lo exponen."""

    es_simulado = True

    def verificar(self, token: str) -> IdentidadVerificada:
        raise RuntimeError(f"fallo interno procesando {token}")


class VerificadorQueRechazaConToken:
    """Rechazo cuyo mensaje (indebidamente) incluye el token."""

    es_simulado = True

    def verificar(self, token: str) -> IdentidadVerificada:
        raise TokenRechazado(f"token rechazado: {token}")


class VerificadorSinContrato:
    """Devuelve algo que no es una IdentidadVerificada."""

    es_simulado = True

    def verificar(self, token: str):  # type: ignore[no-untyped-def]
        return {"uid": "t-admin"}
