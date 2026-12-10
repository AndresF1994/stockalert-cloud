"""Gestor de identidades y cliente de administración SOLO PARA PRUEBAS (C9).

No hay llamadas a GCP: el gestor simula Identity Platform en memoria y el
cliente reenvía al servicio privado dentro del proceso, con las mismas
cabeceras que el cliente real (salvo el ID token de Google, que en Cloud Run
valida IAM antes de llegar a la aplicación)."""

import itertools
from typing import Any

from fastapi.testclient import TestClient

from app.admin.identidades import IdentidadExistente, IdentidadInconsistente, ProveedorIdentidadNoDisponible
from app.api.cliente_admin import CABECERA_CSRF, CABECERA_SESION_REENVIADA


class GestorSimulado:
    es_simulado = True

    def __init__(self) -> None:
        self.cuentas: dict[str, dict[str, Any]] = {}
        self.llamadas: list[tuple[str, str]] = []
        self.fallos: dict[str, Exception] = {}
        self.uid_forzado: str | None = None
        self._secuencia = itertools.count(1)

    def _registrar(self, operacion: str, uid: str) -> None:
        self.llamadas.append((operacion, uid))
        if operacion in self.fallos:
            raise self.fallos[operacion]

    def _cuenta(self, uid: str) -> dict[str, Any]:
        if uid not in self.cuentas:
            raise IdentidadInconsistente("La cuenta no existe en Identity Platform.")
        return self.cuentas[uid]

    def crear_usuario(self, email: str, nombre_visible: str) -> str:
        self._registrar("crear", email)
        if any(c["email"] == email for c in self.cuentas.values()):
            raise IdentidadExistente("Ya existe una cuenta con ese correo en Identity Platform.")
        uid = self.uid_forzado or f"uid-nuevo-{next(self._secuencia)}"
        self.cuentas[uid] = {"email": email, "nombre": nombre_visible, "habilitada": True, "factores": ["totp"],
                             "contrasena_invalidada": False, "tokens_revocados": 0}
        return uid

    def eliminar_usuario(self, uid: str) -> None:
        self._registrar("eliminar", uid)
        self.cuentas.pop(uid, None)

    def establecer_habilitado(self, uid: str, habilitado: bool) -> None:
        self._registrar("habilitar" if habilitado else "deshabilitar", uid)
        self._cuenta(uid)["habilitada"] = habilitado

    def revocar_tokens(self, uid: str) -> None:
        self._registrar("revocar_tokens", uid)
        self._cuenta(uid)["tokens_revocados"] += 1

    def invalidar_contrasena(self, uid: str) -> None:
        self._registrar("invalidar_contrasena", uid)
        self._cuenta(uid)["contrasena_invalidada"] = True

    def eliminar_segundos_factores(self, uid: str) -> None:
        self._registrar("eliminar_factores", uid)
        self._cuenta(uid)["factores"] = []

    def caido(self, *operaciones: str) -> None:
        for operacion in operaciones:
            self.fallos[operacion] = ProveedorIdentidadNoDisponible("Identity Platform no está disponible.")


class ClienteAdministracionEnProceso:
    es_simulado = True

    def __init__(self, privado: TestClient) -> None:
        self.privado = privado
        self.enviadas: list[dict[str, Any]] = []

    def enviar(self, metodo: str, ruta: str, *, sesion: str, csrf: str | None,
               cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        cabeceras = {CABECERA_SESION_REENVIADA: sesion}
        if csrf:
            cabeceras[CABECERA_CSRF] = csrf
        self.enviadas.append({"metodo": metodo, "ruta": ruta, "cabeceras": dict(cabeceras)})
        r = self.privado.request(metodo, ruta, headers=cabeceras, json=cuerpo)
        return r.status_code, r.json()
