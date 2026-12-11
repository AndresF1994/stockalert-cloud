"""Fase 5, F5-1: cabeceras de seguridad, CSP y frontend estático.

- Todas las respuestas del servicio público (API, estáticos, errores) llevan
  las cabeceras de `CABECERAS_COMUNES` y una CSP.
- CSP de la aplicación (`CSP_APLICACION`): solo recursos del mismo origen, sin
  scripts ni estilos en línea, sin `eval` y con Trusted Types obligatorios.
- `/docs` (Swagger UI de FastAPI) necesita su CDN y un script en línea: se sirve
  con una CSP propia que autoriza ese script por su hash SHA-256, calculado sobre
  el HTML exacto de cada respuesta (nunca `'unsafe-inline'` en scripts).
- El frontend se sirve en `/app/` desde `app/static/` (mismo origen).
"""

import base64
import hashlib
import mimetypes
import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

DIRECTORIO_ESTATICOS = Path(__file__).resolve().parent.parent / "static"
PREFIJO_FRONTEND = "/app"
RUTA_DOCS = "/docs"

# F5-2: el SDK web de Firebase (13.5.0, copiado sin modificar en
# app/static/vendor/) importa firebase-app.js por su URL de gstatic. El import
# map en línea de index.html la redirige al archivo local; su hash SHA-256 es el
# ÚNICO script en línea autorizado. El SDK solo se conecta a estas dos APIs.
ORIGENES_IDENTITY_PLATFORM = ("https://identitytoolkit.googleapis.com", "https://securetoken.googleapis.com")
_IMPORT_MAP = re.compile(r'<script type="importmap">(.*?)</script>', re.DOTALL)


def hashes_import_map() -> list[str]:
    html = (DIRECTORIO_ESTATICOS / "index.html").read_text(encoding="utf-8")
    return [hash_csp(m) for m in _IMPORT_MAP.findall(html)]


def hash_csp(contenido: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(contenido.encode("utf-8")).digest()).decode("ascii") + "'"


CSP_APLICACION = "; ".join([
    "default-src 'none'",
    " ".join(["script-src 'self'", *hashes_import_map()]),
    "style-src 'self'",
    "img-src 'self'",
    "font-src 'self'",
    " ".join(["connect-src 'self'", *ORIGENES_IDENTITY_PLATFORM]),
    "manifest-src 'self'",
    "form-action 'self'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
    "object-src 'none'",
    "require-trusted-types-for 'script'",
    "trusted-types 'none'",
])

# Recursos que carga el HTML de Swagger UI generado por FastAPI.
_CDN_SWAGGER = "https://cdn.jsdelivr.net"
_FAVICON_SWAGGER = "https://fastapi.tiangolo.com"

CABECERAS_COMUNES = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    # Los navegadores ignoran HSTS en HTTP (desarrollo local); Cloud Run sirve por HTTPS.
    "Strict-Transport-Security": "max-age=31536000",
}

_SCRIPT_EN_LINEA = re.compile(r"<script>(.*?)</script>", re.DOTALL)


def csp_documentacion(html: str) -> str:
    hashes = " ".join(hash_csp(s) for s in _SCRIPT_EN_LINEA.findall(html))
    return "; ".join([
        "default-src 'none'",
        f"script-src {_CDN_SWAGGER} {hashes}".strip(),
        # Swagger UI aplica estilos en línea a sus componentes (sin scripts).
        f"style-src {_CDN_SWAGGER} 'unsafe-inline'",
        f"img-src 'self' data: {_FAVICON_SWAGGER}",
        "connect-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "object-src 'none'",
    ])


def es_ruta_frontend(ruta: str) -> bool:
    return ruta == PREFIJO_FRONTEND or ruta.startswith(PREFIJO_FRONTEND + "/")


def registrar_documentacion(app: FastAPI) -> None:
    """Sustituye la ruta /docs de FastAPI (crear la app con `docs_url=None`) por
    una equivalente que añade la CSP con el hash del script en línea."""

    async def documentacion(request: Request) -> HTMLResponse:
        raiz = request.scope.get("root_path", "").rstrip("/")
        respuesta = get_swagger_ui_html(openapi_url=raiz + (app.openapi_url or ""),
                                        title=f"{app.title} - Swagger UI",
                                        swagger_ui_parameters=app.swagger_ui_parameters)
        html = bytes(respuesta.body).decode("utf-8")
        respuesta.headers["Content-Security-Policy"] = csp_documentacion(html)
        return respuesta

    app.add_route(RUTA_DOCS, documentacion, include_in_schema=False)


def registrar_cabeceras_seguridad(app: FastAPI) -> None:
    @app.middleware("http")
    async def cabeceras_seguridad(request: Request, call_next):  # type: ignore[no-untyped-def]
        respuesta: Response = await call_next(request)
        for nombre, valor in CABECERAS_COMUNES.items():
            respuesta.headers.setdefault(nombre, valor)
        respuesta.headers.setdefault("Content-Security-Policy", CSP_APLICACION)
        # Estáticos: revalidar siempre (ETag); API y errores: nunca en caché.
        cache = "no-cache" if es_ruta_frontend(request.url.path) else "no-store"
        respuesta.headers.setdefault("Cache-Control", cache)
        return respuesta


def montar_frontend(app: FastAPI) -> None:
    # Los módulos ES exigen un tipo MIME de JavaScript; no depender del registro
    # del sistema operativo (Windows puede asociar .js a otro tipo).
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    mimetypes.add_type("image/svg+xml", ".svg")
    app.mount(PREFIJO_FRONTEND, StaticFiles(directory=DIRECTORIO_ESTATICOS, html=True), name="frontend")
