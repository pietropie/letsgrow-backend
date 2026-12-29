import uuid

from pydantic import BaseModel, field_validator


def _image_for_response(value):
    """strain.image_url guarda a chave do objeto: sai como URL pronta (pré-assinada) ou null."""
    from app.services.storage import strain_image_url_for_response

    return strain_image_url_for_response(value)


class StrainSearchResult(BaseModel):
    """Item leve retornado por GET /strains/search — autocomplete e lista do campo "Variedade"."""

    id: uuid.UUID
    name: str
    strain_type: str | None
    genetics: str | None
    # Novos (aditivos): o app antigo ignora
    slug: str | None = None
    image_url: str | None = None

    model_config = {"from_attributes": True}

    @field_validator("image_url", mode="before")
    @classmethod
    def _resolve_image_url(cls, value):
        return _image_for_response(value)


class StrainResponse(BaseModel):
    """Registro completo de Strain — usado pelo card de informações (GET /strains/match)."""

    id: uuid.UUID
    name: str
    slug: str
    aliases: list[str] | None
    strain_type: str | None
    genetics: str | None
    breeder: str | None
    thc_pct: str | None
    cbd_pct: str | None
    dominant_terpene: str | None
    flowering_days: int | None
    height_cm: str | None
    summary: str | None
    image_url: str | None
    # Caminho do arquivo interno da wiki: não sai para o app (proteção da API). O campo
    # continua na resposta, sempre nulo, para os clientes que já o tipam como opcional.
    source_file: str | None = None

    model_config = {"from_attributes": True}

    @field_validator("image_url", mode="before")
    @classmethod
    def _resolve_image_url(cls, value):
        return _image_for_response(value)

    @field_validator("source_file", mode="before")
    @classmethod
    def _hide_source_file(cls, value):
        return None
