"""Ayudas de pruebas para sesiones de servidor (fase 3, C6)."""

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.api.deps import CABECERA_CSRF, COOKIE_SESION
from app.core.seguridad import IdentidadVerificada

# Las cookies son Secure: el cliente de pruebas debe usar HTTPS.
URL_BASE = "https://testserver"


def identidad(uid: str, **cambios) -> IdentidadVerificada:
    """Identidad verificada con MFA TOTP y autenticación reciente."""
    valores = {"segundo_factor": "totp", "autenticado_en": datetime.now(UTC), **cambios}
    return IdentidadVerificada(uid=uid, **valores)


def abrir_sesion(cliente: TestClient, token: str, *, dispositivo: str = "pytest") -> dict[str, str]:
    """POST /sesiones con el Bearer y devuelve las cabeceras para usar la sesión
    (cookie + X-CSRF-Token). Vacía el almacén de cookies del cliente para que
    cada prueba indique explícitamente qué sesión usa."""
    r = cliente.post("/sesiones", headers={"Authorization": f"Bearer {token}", "User-Agent": dispositivo})
    assert r.status_code == 201, r.text
    secreto = r.cookies[COOKIE_SESION]
    cliente.cookies.clear()
    return {"Cookie": f"{COOKIE_SESION}={secreto}", CABECERA_CSRF: r.json()["csrf_token"]}


def sin_csrf(cabeceras: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in cabeceras.items() if k != CABECERA_CSRF}
