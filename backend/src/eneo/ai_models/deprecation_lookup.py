from __future__ import annotations

from datetime import date
from typing import Optional

from eneo.model_providers.domain.model_defaults_lookup import lookup_model_defaults


def get_litellm_deprecation_date(
    model_name: str, provider_type: Optional[str] = None
) -> Optional[str]:
    """Use the same provider-specific row as pricing and model discovery."""
    info = lookup_model_defaults(model_name, provider_type)
    return info.get("deprecation_date") if info else None


def is_model_deprecated(model_name: str, provider_type: Optional[str] = None) -> bool:
    """Check if a model's deprecation date has passed."""
    dep_date = get_litellm_deprecation_date(model_name, provider_type)
    if not dep_date:
        return False
    return dep_date <= date.today().isoformat()


def is_model_effectively_deprecated(
    model_name: str,
    provider_type: Optional[str] = None,
    manually_deprecated: bool = False,
) -> bool:
    """Return the persisted Eneo deprecation decision.

    LiteLLM metadata is advisory and may change on dependency upgrades. It is
    exposed through ``get_litellm_deprecation_date`` for admin/UI enrichment,
    but must not silently change access to an already configured Eneo model.
    """
    return manually_deprecated
