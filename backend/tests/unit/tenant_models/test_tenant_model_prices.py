"""A token rate is scoped to the completion deployment, not its display name."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from eneo.completion_models.presentation.tenant_completion_models_router import (
    TenantCompletionModelUpdate,
)
from eneo.tenant_models.application import tenant_model_service

INPUT = Decimal("0.0000025")
OUTPUT = Decimal("0.00001")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (TenantCompletionModelUpdate(name="gpt-4o-mini"), (None, None)),
        (
            TenantCompletionModelUpdate(
                name="gpt-4o-mini", input_cost_per_token=Decimal(0)
            ),
            (Decimal(0), None),
        ),
        (
            TenantCompletionModelUpdate(
                name="gpt-4o-mini",
                input_cost_per_token=INPUT,
                output_cost_per_token=OUTPUT,
            ),
            (INPUT, OUTPUT),
        ),
        (
            TenantCompletionModelUpdate(name="gpt-4o", description="Updated"),
            (INPUT, OUTPUT),
        ),
        (TenantCompletionModelUpdate(display_name="New label"), (INPUT, OUTPUT)),
        (TenantCompletionModelUpdate(output_cost_per_token=None), (INPUT, None)),
    ],
)
async def test_update_only_keeps_implicit_prices_for_the_same_model(payload, expected):
    model = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        provider_id=uuid4(),
        name="gpt-4o",
        reasoning=False,
        model_kwargs_capabilities=None,
        input_cost_per_token=INPUT,
        output_cost_per_token=OUTPUT,
    )
    session = AsyncMock()
    session.execute.return_value = MagicMock()
    session.execute.return_value.scalar_one_or_none.return_value = model
    service = tenant_model_service.TenantCompletionModelService(
        session, SimpleNamespace(tenant_id=model.tenant_id)
    )
    with (
        patch.object(tenant_model_service, "ModelProviderRepository") as providers,
        patch.object(tenant_model_service, "CompletionModelRepository") as models,
        patch.object(
            tenant_model_service,
            "_validate_unique_display_name",
            new_callable=AsyncMock,
        ),
    ):
        providers.return_value.get_by_id = AsyncMock(
            return_value=SimpleNamespace(provider_type="openai")
        )
        models.return_value.one = AsyncMock(return_value=model)
        updated = await service.update(model.id, payload)
    assert (updated.input_cost_per_token, updated.output_cost_per_token) == expected
