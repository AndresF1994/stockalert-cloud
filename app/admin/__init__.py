"""Servicio PRIVADO de administración de identidades (fase 3, C9).

Se despliega como un servicio de Cloud Run separado, con invocación restringida
por IAM (`roles/run.invoker` solo para la cuenta de servicio del servicio
público). Entrada: `uvicorn app.admin.main:create_admin_app --factory`.
El servicio público nunca importa este paquete.
"""
