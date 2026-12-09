"""Esquemas de sedes y catálogo."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.comun import TextoCorto


class SedeLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    codigo: str
    nombre: str
    activa: bool


class FabricanteCrear(BaseModel):
    nombre: TextoCorto


class FabricanteLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nombre: str
    activo: bool


class MedicamentoCrear(BaseModel):
    nombre: TextoCorto
    principio_activo: TextoCorto


class MedicamentoLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nombre: str
    principio_activo: str
    activo: bool


class PresentacionCrear(BaseModel):
    medicamento_id: int = Field(gt=0)
    descripcion: TextoCorto
    forma_farmaceutica: TextoCorto
    concentracion: TextoCorto
    unidad: TextoCorto = Field(description="Unidad de la cantidad (p. ej. caja, frasco).")
    control_especial: bool = False
    requiere_formula: bool = False
    cadena_frio: bool = False
    registro_sanitario: str | None = Field(default=None, max_length=60)


class PresentacionLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    medicamento_id: int
    descripcion: str
    forma_farmaceutica: str
    concentracion: str
    unidad: str
    control_especial: bool
    requiere_formula: bool
    cadena_frio: bool
    registro_sanitario: str | None
    activa: bool


class LoteCrear(BaseModel):
    presentacion_id: int = Field(gt=0)
    fabricante_id: int = Field(gt=0)
    numero: TextoCorto
    fecha_vencimiento: date


class LoteCorregirVencimiento(BaseModel):
    fecha_vencimiento: date
    motivo: TextoCorto


class LoteLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    presentacion_id: int
    fabricante_id: int
    numero: str
    fecha_vencimiento: date
    vencido: bool = False
