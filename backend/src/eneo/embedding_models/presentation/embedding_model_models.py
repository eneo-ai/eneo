from decimal import Decimal
from typing import Optional
from uuid import UUID

from pydantic import BaseModel

from eneo.embedding_models.domain.embedding_model import EmbeddingModel
from eneo.main.models import NOT_PROVIDED, BaseResponse, ModelId, NotProvided
from eneo.model_providers.domain.model_route import model_route_issue
from eneo.model_providers.presentation.model_provider_models import OptionalRouteIssue
from eneo.security_classifications.presentation.security_classification_models import (
    SecurityClassificationPublic,
)


class EmbeddingModelPublic(BaseResponse):
    name: str
    nickname: Optional[str] = None
    family: Optional[str] = None
    is_deprecated: bool
    open_source: bool
    dimensions: Optional[int] = None
    max_input: Optional[int] = None
    max_batch_size: Optional[int] = None
    hf_link: Optional[str] = None
    stability: Optional[str] = None
    hosting: Optional[str] = None
    description: Optional[str] = None
    org: Optional[str] = None
    litellm_model_name: Optional[str] = None
    input_cost_per_token: Optional[Decimal] = None
    output_cost_per_token: Optional[Decimal] = None
    can_access: bool = False
    is_locked: bool = True
    lock_reason: Optional[str] = None
    is_org_enabled: bool = False
    credential_provider: Optional[str] = None
    security_classification: Optional[SecurityClassificationPublic] = None
    # Tenant model fields
    tenant_id: Optional[UUID] = None
    provider_id: Optional[UUID] = None
    # Provider info for grouped display in UI
    provider_name: Optional[str] = None
    provider_type: Optional[str] = None
    route_issue: OptionalRouteIssue = None
    deprecation_date: Optional[str] = None

    @classmethod
    def from_domain(cls, model: EmbeddingModel):
        security_classification = None
        if model.security_classification:
            security_classification = SecurityClassificationPublic.from_domain(
                model.security_classification,
                return_none_if_not_enabled=False,
            )

        return cls(
            id=model.id,
            created_at=model.created_at,
            updated_at=model.updated_at,
            name=model.name,
            nickname=model.nickname,
            family=model.family,
            is_deprecated=model.is_effectively_deprecated,
            open_source=model.open_source,
            max_input=model.max_input,
            max_batch_size=model.max_batch_size,
            hf_link=model.hf_link,
            stability=model.stability,
            hosting=model.hosting,
            description=model.description,
            org=model.org,
            litellm_model_name=model.litellm_model_name,
            input_cost_per_token=getattr(model, "input_cost_per_token", None),
            output_cost_per_token=getattr(model, "output_cost_per_token", None),
            dimensions=model.dimensions,
            can_access=model.can_access,
            is_locked=model.is_locked,
            lock_reason=model.lock_reason,
            is_org_enabled=model.is_org_enabled,
            credential_provider=model.get_credential_provider_name(),
            security_classification=security_classification,
            tenant_id=model.tenant_id,
            provider_id=model.provider_id,
            provider_name=model.provider_name,
            provider_type=model.provider_type,
            route_issue=model_route_issue(
                model_name=model.name,
                provider_type=model.provider_type,
                litellm_model_name=model.litellm_model_name,
            ),
            deprecation_date=model.litellm_deprecation_date,
        )


class EmbeddingModelSecurityStatus(EmbeddingModelPublic):
    meets_security_classification: Optional[bool] = None


class EmbeddingModelUpdate(BaseModel):
    is_org_enabled: bool | NotProvided = NOT_PROVIDED
    security_classification: ModelId | None | NotProvided = NOT_PROVIDED
