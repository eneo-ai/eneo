from decimal import Decimal
from typing import Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field

from eneo.main.models import NOT_PROVIDED, ModelId, NotProvided
from eneo.security_classifications.presentation.security_classification_models import (
    SecurityClassificationPublic,
)
from eneo.transcription_models.domain.transcription_model import TranscriptionModel


class TranscriptionModelPublic(BaseModel):
    id: UUID
    name: str
    nickname: str
    family: Optional[str] = None
    is_deprecated: bool
    stability: Optional[str] = None
    hosting: Optional[str] = None
    open_source: Optional[bool] = None
    description: Optional[str] = None
    hf_link: Optional[str] = None
    org: Optional[str] = None
    cost_per_minute: Optional[Decimal] = None
    can_access: bool = False
    is_locked: bool = True
    lock_reason: Optional[str] = None
    is_org_enabled: bool = False
    is_org_default: bool = False
    credential_provider: Optional[str] = None
    security_classification: Optional[SecurityClassificationPublic] = None
    # Tenant model fields
    tenant_id: Optional[UUID] = None
    provider_id: Optional[UUID] = None
    # Provider info for grouped display in UI
    provider_name: Optional[str] = None
    provider_type: Optional[str] = None
    deprecation_date: Optional[str] = None
    migrated_to_model_id: Optional[UUID] = None

    @classmethod
    def from_domain(cls, model: TranscriptionModel):
        return cls(
            id=model.id,
            name=model.name,
            nickname=model.nickname or "",
            family=model.family,
            is_deprecated=model.is_effectively_deprecated,
            stability=model.stability,
            hosting=model.hosting,
            open_source=model.open_source,
            description=model.description,
            hf_link=model.hf_link,
            org=model.org,
            cost_per_minute=getattr(model, "cost_per_minute", None),
            can_access=model.can_access,
            is_locked=model.is_locked,
            lock_reason=model.lock_reason,
            is_org_enabled=model.is_org_enabled,
            is_org_default=model.is_org_default,
            credential_provider=model.get_credential_provider_name(),
            security_classification=SecurityClassificationPublic.from_domain(
                model.security_classification,
                return_none_if_not_enabled=False,
            ),
            tenant_id=model.tenant_id,
            provider_id=model.provider_id,
            provider_name=model.provider_name,
            provider_type=model.provider_type,
            deprecation_date=model.litellm_deprecation_date,
            migrated_to_model_id=model.migrated_to_model_id,
        )


class TranscriptionModelSecurityStatus(TranscriptionModelPublic):
    meets_security_classification: Optional[bool] = None


class SpaceTranscriptionModelPublic(TranscriptionModelPublic):
    """A transcription model as a space, or an app in it, refers to it."""

    usable_in_space: bool = Field(
        description=(
            "Whether audio in the space may be sent to the model: the space has "
            "it, it can be accessed and it meets the space's security "
            "classification. A space and its apps can keep a model that no longer "
            "is usable, but an app run with audio is then refused with error "
            "code 9100."
        )
    )

    @classmethod
    def for_space(
        cls, model: TranscriptionModel, *, usable: bool
    ) -> "SpaceTranscriptionModelPublic":
        return cls(
            **dict(TranscriptionModelPublic.from_domain(model)),
            usable_in_space=usable,
        )


class TranscriptionModelUsageStats(BaseModel):
    """Live count of what a transcription model migration would move.

    Transcription has no pre-aggregated usage-stats table (unlike completion);
    these counts come straight from the migration engine's entity counters.
    """

    model_id: UUID
    apps_count: int = 0
    spaces_count: int = 0
    total_count: int = 0


class TranscriptionUsageEntity(BaseModel):
    """One entity using a transcription model. Shape matches completion's
    ModelUsageDetail so the migrate dialog can render both with one component."""

    entity_id: UUID
    entity_name: str
    entity_type: str = "app"
    space_name: Optional[str] = None
    owner_name: Optional[str] = None


class TranscriptionModelUsageDetails(BaseModel):
    items: list[TranscriptionUsageEntity] = []
    total: int = 0


class TranscriptionModelUpdate(BaseModel):
    is_org_enabled: Optional[bool] = None
    is_org_default: Optional[bool] = None
    security_classification: Union[ModelId, None, NotProvided] = NOT_PROVIDED
