"""Tests for org-controlled model pricing visibility.

The presentation assembler must drop input/output prices when the tenant has
opted out of showing pricing to users, and keep them otherwise.
"""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from eneo.ai_models.completion_models.completion_model import (
    CompletionModelPublic,
    CompletionModelSecurityStatus,
)
from eneo.completion_models.domain.completion_model import CompletionModel
from eneo.completion_models.presentation.completion_model_assembler import (
    CompletionModelAssembler,
)


class MockUser:
    def __init__(self):
        self.id = uuid4()
        self.tenant_id = uuid4()
        self.tenant = None


def _make_model():
    return CompletionModel(
        user=MockUser(),
        id=uuid4(),
        created_at=datetime.now(),
        updated_at=datetime.now(),
        nickname="gpt-4o",
        name="gpt-4o",
        max_input_tokens=128000,
        max_output_tokens=4096,
        vision=False,
        family="openai",
        hosting="usa",
        org="OpenAI",
        stability="stable",
        open_source=False,
        description=None,
        nr_billion_parameters=None,
        hf_link=None,
        is_deprecated=False,
        deployment_name=None,
        is_org_enabled=True,
        is_org_default=False,
        reasoning=False,
        provider_type="openai",
        input_cost_per_token=Decimal("0.000005"),
        output_cost_per_token=Decimal("0.000015"),
    )


def test_pricing_kept_when_visible():
    assembler = CompletionModelAssembler()
    public = assembler.from_completion_model_to_model(_make_model(), show_pricing=True)

    assert public.input_cost_per_token == Decimal("0.000005")
    assert public.output_cost_per_token == Decimal("0.000015")


def test_pricing_hidden_when_not_visible():
    assembler = CompletionModelAssembler()
    public = assembler.from_completion_model_to_model(_make_model(), show_pricing=False)

    assert public.input_cost_per_token is None
    assert public.output_cost_per_token is None


def test_pricing_visible_by_default():
    assembler = CompletionModelAssembler()
    public = assembler.from_completion_model_to_model(_make_model())

    assert public.input_cost_per_token == Decimal("0.000005")
    assert public.output_cost_per_token == Decimal("0.000015")


def test_domain_projection_hides_pricing_when_not_visible():
    public = CompletionModelPublic.from_domain(_make_model(), show_pricing=False)

    assert public.input_cost_per_token is None
    assert public.output_cost_per_token is None


def test_security_status_projection_hides_pricing_when_not_visible():
    public = CompletionModelSecurityStatus.from_domain(
        _make_model(), show_pricing=False
    )

    assert public.input_cost_per_token is None
    assert public.output_cost_per_token is None


def test_blocked_region_is_reported_even_when_pricing_is_hidden():
    model = _make_model()
    model.provider_type = "bedrock"
    model.name = "ap-southeast-99/example"
    model.nickname = None
    assembler = CompletionModelAssembler()

    def responses():
        return [
            CompletionModelSecurityStatus.from_domain(model, show_pricing=False),
            assembler.from_completion_model_to_model(model, show_pricing=False),
            assembler.from_completion_models_to_models(
                [model], show_pricing=False
            ).items[0],
        ]

    for public in responses():
        assert (
            public.model_dump(mode="json")["route_issue"]
            == "unsupported_bedrock_region"
        )
        assert public.nickname == model.name
        assert public.input_cost_per_token is None
        assert public.output_cost_per_token is None
        assert not public.is_deprecated

    model.name = "eu-west-1/example"
    for healthy in responses():
        assert "route_issue" not in healthy.model_dump(mode="json")
