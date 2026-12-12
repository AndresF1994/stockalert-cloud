"""Cloud Run Job: comparación de precios con competidores usando Gemini (Vertex AI).

    python -m ia_precios.main

Flujo (una ejecución, normalmente diaria con Cloud Scheduler):
1. Lee de Cloud SQL, en una transacción de solo lectura, el catálogo y los
   precios de venta de la cadena.
2. Descarga del bucket las páginas HTML de los competidores (competidores/*.html).
   Son páginas SIMULADAS: no se hace scraping de sitios reales (términos de uso).
3. Por cada página, Gemini extrae productos y precios y los empareja con el
   catálogo (salida JSON con esquema). El código valida esa respuesta.
4. Guarda en la tabla `precio_competidor` el último precio de cada competidor
   emparejado (lo único que escribe en la base). La aplicación lo usa para
   alertar cuando el administrador fija un precio por encima de la competencia.
5. Compara precios y escribe el reporte en el bucket (reportes/): un CSV por
   ejecución, `ultimo.csv` y `resumen.csv`. Las alertas también van al log.

Variables de entorno: DATABASE_URL (secreto), BUCKET_IA, GCP_PROJECT_ID,
MODELO_GEMINI (por defecto gemini-3.5-flash), UBICACION_GEMINI (por defecto
global) y UMBRAL_ALERTA_PCT (por defecto 10).
"""

import csv
import io
import json
import os
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import quote

from ia_precios.comparador import (
    ESQUEMA_RESPUESTA,
    Oferta,
    Presentacion,
    comparar,
    construir_prompt,
    resumen_mercado,
    validar_respuesta,
)

PREFIJO_PAGINAS = "competidores/"
PREFIJO_REPORTES = "reportes/"
COLUMNAS_DETALLE = ["presentacion_id", "producto", "nuestro_precio", "competidor", "nombre_en_pagina",
                    "precio_competidor", "diferencia_pct", "confianza", "alerta"]
COLUMNAS_RESUMEN = ["presentacion_id", "producto", "nuestro_precio", "minimo_mercado", "promedio_mercado",
                    "competidores", "alertas"]


def leer_catalogo(database_url: str) -> list[Presentacion]:
    import psycopg

    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url) as conexion:
        conexion.execute("SET TRANSACTION READ ONLY")
        filas = conexion.execute(
            "SELECT p.id, m.nombre || ' · ' || p.descripcion || ' ' || p.concentracion, pv.precio_cop "
            "FROM presentacion p JOIN medicamento m ON m.id = p.medicamento_id "
            "LEFT JOIN precio_venta pv ON pv.presentacion_id = p.id "
            "WHERE p.activa ORDER BY p.id"
        ).fetchall()
    return [Presentacion(id=f[0], etiqueta=f[1], precio_cop=f[2]) for f in filas]


def guardar_precios_competidores(database_url: str, ofertas: list[Oferta]) -> int:
    """Guarda (o actualiza) el último precio de cada competidor por presentación,
    en una sola transacción. Solo ofertas emparejadas con el catálogo."""
    import psycopg

    filas = [(o.presentacion_id, o.competidor[:120], o.nombre_en_pagina[:200], o.precio_cop, o.confianza)
             for o in ofertas if o.presentacion_id is not None]
    if not filas:
        return 0
    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url) as conexion, conexion.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO precio_competidor (presentacion_id, competidor, nombre_en_pagina, precio_cop, confianza) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (presentacion_id, competidor) DO UPDATE SET "
            "nombre_en_pagina = EXCLUDED.nombre_en_pagina, precio_cop = EXCLUDED.precio_cop, "
            "confianza = EXCLUDED.confianza, extraido_en = clock_timestamp()",
            filas,
        )
    return len(filas)


class Nube:
    """Cliente mínimo de Cloud Storage y Vertex AI por REST con ADC (sin SDK extra)."""

    def __init__(self, proyecto: str, bucket: str, modelo: str, ubicacion: str) -> None:
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        credenciales, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        self.http = AuthorizedSession(credenciales)
        self.bucket, self.proyecto, self.modelo, self.ubicacion = bucket, proyecto, modelo, ubicacion

    def listar_paginas(self) -> list[str]:
        r = self.http.get(f"https://storage.googleapis.com/storage/v1/b/{self.bucket}/o",
                          params={"prefix": PREFIJO_PAGINAS}, timeout=30)
        r.raise_for_status()
        return sorted(o["name"] for o in r.json().get("items", []) if o["name"].endswith(".html"))

    def leer(self, nombre: str) -> str:
        r = self.http.get(f"https://storage.googleapis.com/storage/v1/b/{self.bucket}/o/{quote(nombre, safe='')}",
                          params={"alt": "media"}, timeout=30)
        r.raise_for_status()
        return r.content.decode("utf-8")

    def escribir(self, nombre: str, contenido: str, tipo: str = "text/csv") -> None:
        r = self.http.post(f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket}/o",
                           params={"uploadType": "media", "name": nombre},
                           data=contenido.encode("utf-8"), headers={"Content-Type": f"{tipo}; charset=utf-8"},
                           timeout=30)
        r.raise_for_status()

    def preguntar(self, prompt: str) -> object:
        host = "aiplatform.googleapis.com" if self.ubicacion == "global" else f"{self.ubicacion}-aiplatform.googleapis.com"
        url = (f"https://{host}/v1/projects/{self.proyecto}/locations/{self.ubicacion}"
               f"/publishers/google/models/{self.modelo}:generateContent")
        cuerpo = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "responseSchema": ESQUEMA_RESPUESTA},
        }
        r = self.http.post(url, json=cuerpo, timeout=120)
        r.raise_for_status()
        texto = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
        return json.loads(texto)


def a_csv(filas: list[dict], columnas: list[str]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=columnas)
    escritor.writeheader()
    escritor.writerows(filas)
    return salida.getvalue()


def ejecutar(catalogo: list[Presentacion], paginas: dict[str, str], preguntar: Callable[[str], object],
             umbral_pct: float, log: Callable[[str], None] = print
             ) -> tuple[list[dict], list[dict], list[str], list[Oferta]]:
    """Orquesta extracción, validación y comparación. Una página que falla no
    detiene las demás: se registra y se informa al final."""
    ids = {p.id for p in catalogo}
    ofertas: list[Oferta] = []
    fallidas = []
    for nombre, html in paginas.items():
        competidor = nombre.removeprefix(PREFIJO_PAGINAS).removesuffix(".html")
        try:
            nuevas = validar_respuesta(preguntar(construir_prompt(catalogo, competidor, html)), competidor, ids)
        except Exception as error:  # noqa: BLE001 - se informa y se sigue con las demás páginas
            log(f"ERROR {competidor}: {type(error).__name__}: {str(error)[:200]}")
            fallidas.append(competidor)
            continue
        emparejadas = sum(o.presentacion_id is not None for o in nuevas)
        log(f"{competidor}: {len(nuevas)} productos extraídos, {emparejadas} emparejados con el catálogo")
        ofertas.extend(nuevas)
    filas = comparar(catalogo, ofertas, umbral_pct)
    sin_precio = [p.etiqueta for p in catalogo if p.precio_cop is None]
    if sin_precio:
        log(f"Aviso: {len(sin_precio)} presentaciones sin precio propio (no se comparan): {', '.join(sin_precio)}")
    for f in filas:
        if f["alerta"] == "SI":
            log(f"ALERTA PRECIO: {f['producto']} — nuestro ${f['nuestro_precio']:,} vs {f['competidor']} "
                f"${f['precio_competidor']:,} (+{f['diferencia_pct']}%)")
    return filas, resumen_mercado(catalogo, filas), fallidas, ofertas


def main() -> int:
    proyecto = os.environ["GCP_PROJECT_ID"]
    bucket = os.environ["BUCKET_IA"]
    umbral = float(os.environ.get("UMBRAL_ALERTA_PCT", "10"))
    nube = Nube(proyecto, bucket, os.environ.get("MODELO_GEMINI", "gemini-3.5-flash"),
                os.environ.get("UBICACION_GEMINI", "global"))
    catalogo = leer_catalogo(os.environ["DATABASE_URL"])
    paginas = {n: nube.leer(n) for n in nube.listar_paginas()}
    print(f"Catálogo: {len(catalogo)} presentaciones. Páginas de competidores: {len(paginas)}.")
    if not paginas:
        print(f"No hay páginas en gs://{bucket}/{PREFIJO_PAGINAS}")
        return 1
    filas, resumen, fallidas, ofertas = ejecutar(catalogo, paginas, nube.preguntar, umbral)
    guardados = guardar_precios_competidores(os.environ["DATABASE_URL"], ofertas)
    print(f"Precios de competidores guardados en la base: {guardados}.")
    marca = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    detalle = a_csv(filas, COLUMNAS_DETALLE)
    nube.escribir(f"{PREFIJO_REPORTES}reporte-{marca}.csv", detalle)
    nube.escribir(f"{PREFIJO_REPORTES}ultimo.csv", detalle)
    nube.escribir(f"{PREFIJO_REPORTES}resumen.csv", a_csv(resumen, COLUMNAS_RESUMEN))
    alertas = sum(f["alerta"] == "SI" for f in filas)
    print(f"Reporte: {len(filas)} comparaciones, {alertas} alertas. gs://{bucket}/{PREFIJO_REPORTES}ultimo.csv")
    return 2 if fallidas else 0


if __name__ == "__main__":
    sys.exit(main())
