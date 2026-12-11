"""Punto de entrada del publicador del outbox como Cloud Run Job (fase 4).

PT-03 (APROBADO 2026-12-10): Cloud Run Job ejecutado cada 5 minutos por Cloud
Scheduler. Cada ejecución publica lotes hasta vaciar los pendientes listos o
agotar el tiempo máximo (por defecto 240 s, menor que el intervalo); dos
ejecuciones solapadas son seguras (`FOR UPDATE SKIP LOCKED`).

Uso:
    python -m scripts.publicar_outbox [--lote 50] [--max-segundos 240]

Requiere GCP_PROJECT_ID, PUBSUB_TEMA_EVENTOS y Application Default
Credentials (cuenta `sa-publicador-outbox`, rol de BD `stockalert_publicador`).
Código de salida: 0 sin fallos; 1 si algún evento falló (queda pendiente y se
reintenta; nunca se descarta); 2 si falta configuración.
"""

import argparse
import logging
import sys
import time

from app.core.config import Settings, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.eventos.pubsub import PublicadorPubSub
from app.services.publicador_outbox import PublicadorEventos, ResultadoPublicacion, pendientes, publicar_pendientes

registro = logging.getLogger("stockalert.publicador_job")


class ConfiguracionIncompleta(RuntimeError):
    pass


def ejecutar(settings: Settings, *, publicador: PublicadorEventos | None = None, lote: int = 50,
             max_segundos: float = 240.0) -> ResultadoPublicacion:
    if publicador is None:
        if not settings.gcp_project_id or not settings.pubsub_tema_eventos:
            raise ConfiguracionIncompleta("Faltan GCP_PROJECT_ID o PUBSUB_TEMA_EVENTOS.")
        publicador = PublicadorPubSub(settings.gcp_project_id, settings.pubsub_tema_eventos)
    engine = crear_engine(settings)
    try:
        factory = crear_session_factory(engine)
        total_publicados = total_fallidos = 0
        limite = time.monotonic() + max_segundos
        while time.monotonic() < limite:
            r = publicar_pendientes(factory, publicador, lote=lote)
            total_publicados += r.publicados
            total_fallidos += r.fallidos
            if r.publicados == 0:  # nada listo (o solo fallos en espera)
                break
        with factory() as session:
            registro.info("Publicador: %d publicados, %d fallidos, estado %s", total_publicados, total_fallidos,
                          pendientes(session))
        return ResultadoPublicacion(total_publicados, total_fallidos)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publica los eventos pendientes del outbox en Pub/Sub.")
    parser.add_argument("--lote", type=int, default=50)
    parser.add_argument("--max-segundos", type=float, default=240.0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        resultado = ejecutar(get_settings(), lote=args.lote, max_segundos=args.max_segundos)
    except ConfiguracionIncompleta as error:
        print(str(error), file=sys.stderr)
        return 2
    print(f"publicados={resultado.publicados} fallidos={resultado.fallidos}")
    return 1 if resultado.fallidos else 0


if __name__ == "__main__":
    raise SystemExit(main())
