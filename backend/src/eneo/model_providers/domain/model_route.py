from typing import Literal

from eneo.main.exceptions import BadRequestException
from eneo.model_providers.infrastructure.provider_type_support import (
    has_unsupported_bedrock_region,
)
from eneo.tenants.provider_field_config import get_canonical_provider_type

MAX_MODEL_ROUTE_LENGTH = 1024
ModelRouteIssue = Literal["unsupported_bedrock_region"]


def model_route_issue(
    *,
    model_name: str,
    provider_type: str | None = None,
    litellm_model_name: str | None = None,
) -> ModelRouteIssue | None:
    """Explain a blocked route without preventing admins from listing or editing it."""
    if not provider_type:
        provider_type, _, model_name = (litellm_model_name or model_name).partition("/")
    if get_canonical_provider_type(
        provider_type
    ) == "bedrock" and has_unsupported_bedrock_region(model_name):
        return "unsupported_bedrock_region"
    return None


def resolve_model_route(
    *,
    model_name: str,
    provider_type: str | None = None,
    litellm_model_name: str | None = None,
) -> str:
    """Return the provider-qualified route used for LiteLLM operations."""
    if provider_type:
        route = f"{get_canonical_provider_type(provider_type)}/{model_name}"
    else:
        route = litellm_model_name or model_name
    if len(route) > MAX_MODEL_ROUTE_LENGTH:
        raise ValueError(
            f"Model route cannot exceed {MAX_MODEL_ROUTE_LENGTH} characters"
        )
    issue = model_route_issue(model_name=route)
    if issue is not None:
        # A regional ID that LiteLLM cannot parse would be sent to the
        # default AWS region, including for previously saved models.
        raise BadRequestException(
            "LiteLLM cannot route this Bedrock region. Choose a supported region.",
            code=issue,
        )
    return route
