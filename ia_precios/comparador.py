"""Lógica pura del comparador de precios con IA (sin red, sin base de datos).

La IA (Gemini) solo hace dos cosas: EXTRAER productos y precios de páginas con
formatos distintos y EMPAREJARLOS con el catálogo. Todo lo demás (validar su
respuesta, comparar y decidir alertas) es código determinista y probado: nunca
se confía a ciegas en la salida del modelo.
"""

from dataclasses import dataclass

CONFIANZAS = ("alta", "media", "baja")
PRECIO_MAXIMO_COP = 100_000_000


@dataclass(frozen=True)
class Presentacion:
    id: int
    etiqueta: str
    precio_cop: int | None


@dataclass(frozen=True)
class Oferta:
    competidor: str
    nombre_en_pagina: str
    presentacion_id: int | None
    precio_cop: int
    confianza: str


ESQUEMA_RESPUESTA = {
    "type": "OBJECT",
    "properties": {
        "productos": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "nombre_en_pagina": {"type": "STRING"},
                    "presentacion_id": {"type": "INTEGER", "nullable": True},
                    "precio_cop": {"type": "INTEGER"},
                    "confianza": {"type": "STRING", "enum": list(CONFIANZAS)},
                },
                "required": ["nombre_en_pagina", "presentacion_id", "precio_cop", "confianza"],
            },
        }
    },
    "required": ["productos"],
}


def construir_prompt(catalogo: list[Presentacion], competidor: str, html: str) -> str:
    lineas = "\n".join(f"- id {p.id}: {p.etiqueta}" for p in catalogo)
    return (
        "Eres un asistente de inteligencia de precios para una cadena de droguerías.\n"
        f"Te doy el HTML de la página de un competidor ({competidor}) y nuestro catálogo.\n\n"
        "1. Extrae TODOS los productos que la página ofrece con su precio de venta ACTUAL en pesos "
        "colombianos enteros (si hay precio anterior y precio de oferta, usa el de oferta; ignora "
        "puntos de miles y el símbolo $).\n"
        "2. Para cada producto, indica el id de nuestro catálogo que corresponde EXACTAMENTE al mismo "
        "medicamento, concentración y tamaño de empaque. Si el empaque o la concentración son "
        "distintos, o no está en el catálogo, usa null. No adivines.\n"
        "3. confianza: 'alta' si el emparejamiento es inequívoco, 'media' si hay alguna duda, "
        "'baja' si es dudoso.\n\n"
        f"Nuestro catálogo:\n{lineas}\n\nHTML del competidor:\n{html}"
    )


def validar_respuesta(datos: object, competidor: str, ids_validos: set[int]) -> list[Oferta]:
    """Convierte la respuesta del modelo en ofertas válidas. Descarta lo que no
    cumple el formato; un id inexistente en el catálogo se trata como sin pareja."""
    if not isinstance(datos, dict) or not isinstance(datos.get("productos"), list):
        raise ValueError("La respuesta del modelo no tiene la lista 'productos'.")
    ofertas = []
    for item in datos["productos"]:
        if not isinstance(item, dict):
            continue
        nombre, precio = item.get("nombre_en_pagina"), item.get("precio_cop")
        confianza, pid = item.get("confianza"), item.get("presentacion_id")
        if not isinstance(nombre, str) or not nombre.strip():
            continue
        if isinstance(precio, bool) or not isinstance(precio, int) or not 0 < precio <= PRECIO_MAXIMO_COP:
            continue
        if confianza not in CONFIANZAS:
            confianza = "baja"
        if isinstance(pid, bool) or not isinstance(pid, int) or pid not in ids_validos:
            pid = None
        ofertas.append(Oferta(competidor, nombre.strip(), pid, precio, confianza))
    return ofertas


def diferencia_pct(nuestro: int, competidor: int) -> float:
    """Cuánto más caro (+) o más barato (-) es nuestro precio frente al competidor."""
    return round((nuestro - competidor) * 100 / competidor, 1)


def comparar(catalogo: list[Presentacion], ofertas: list[Oferta], umbral_pct: float) -> list[dict]:
    """Una fila por oferta emparejada. Alerta si nuestro precio supera al del
    competidor en más del umbral. Las de confianza baja se informan sin alerta."""
    por_id = {p.id: p for p in catalogo}
    filas = []
    for o in sorted(ofertas, key=lambda o: (o.presentacion_id or 0, o.competidor)):
        if o.presentacion_id is None:
            continue
        p = por_id[o.presentacion_id]
        dif = diferencia_pct(p.precio_cop, o.precio_cop) if p.precio_cop else None
        alerta = dif is not None and dif > umbral_pct and o.confianza != "baja"
        filas.append({
            "presentacion_id": p.id, "producto": p.etiqueta, "nuestro_precio": p.precio_cop,
            "competidor": o.competidor, "nombre_en_pagina": o.nombre_en_pagina,
            "precio_competidor": o.precio_cop, "diferencia_pct": dif, "confianza": o.confianza,
            "alerta": "SI" if alerta else "NO",
        })
    return filas


def resumen_mercado(catalogo: list[Presentacion], filas: list[dict]) -> list[dict]:
    """Por presentación: nuestro precio, mínimo y promedio del mercado y alertas."""
    salida = []
    for p in catalogo:
        propias = [f for f in filas if f["presentacion_id"] == p.id]
        if not propias:
            continue
        precios = [f["precio_competidor"] for f in propias]
        salida.append({
            "presentacion_id": p.id, "producto": p.etiqueta, "nuestro_precio": p.precio_cop,
            "minimo_mercado": min(precios), "promedio_mercado": round(sum(precios) / len(precios)),
            "competidores": len(precios), "alertas": sum(f["alerta"] == "SI" for f in propias),
        })
    return salida
