from typing import TYPE_CHECKING

from eneo.ai_models.completion_models.completion_model import CompletionModelSparse
from eneo.completion_models.presentation import (
    CompletionModelPublic,
)
from eneo.server import protocol

if TYPE_CHECKING:
    from eneo.completion_models.domain import CompletionModel


class CompletionModelAssembler:
    def from_completion_model_to_model(
        self, completion_model: "CompletionModel", *, show_pricing: bool = True
    ) -> CompletionModelPublic:
        return CompletionModelPublic.from_domain(
            completion_model, show_pricing=show_pricing
        )

    @staticmethod
    def from_completion_model_to_sparse(
        completion_model: "CompletionModel | CompletionModelSparse",
        *,
        show_pricing: bool = True,
    ) -> CompletionModelSparse:
        """
        Converts a domain CompletionModel to a CompletionModelSparse instance.
        CompletionModelSparse is used for lightweight representations where
        calculated properties and organizational settings are not needed.
        """
        return CompletionModelSparse(
            created_at=completion_model.created_at,
            updated_at=completion_model.updated_at,
            id=completion_model.id,
            name=completion_model.name,
            nickname=completion_model.nickname or completion_model.name,
            family=completion_model.family,
            max_input_tokens=completion_model.max_input_tokens,
            max_output_tokens=completion_model.max_output_tokens,
            is_deprecated=completion_model.is_deprecated,
            nr_billion_parameters=completion_model.nr_billion_parameters,
            hf_link=completion_model.hf_link,
            stability=completion_model.stability,
            hosting=completion_model.hosting,
            open_source=completion_model.open_source,
            description=completion_model.description,
            deployment_name=completion_model.deployment_name,
            org=completion_model.org,
            vision=completion_model.vision,
            reasoning=completion_model.reasoning,
            supports_tool_calling=completion_model.supports_tool_calling,
            base_url=completion_model.base_url,
            litellm_model_name=completion_model.litellm_model_name,
            model_kwargs_capabilities=completion_model.model_kwargs_capabilities,
            input_cost_per_token=(
                getattr(completion_model, "input_cost_per_token", None)
                if show_pricing
                else None
            ),
            output_cost_per_token=(
                getattr(completion_model, "output_cost_per_token", None)
                if show_pricing
                else None
            ),
            provider_type=completion_model.provider_type,
        )

    def from_completion_models_to_models(
        self, completion_models: list["CompletionModel"], *, show_pricing: bool = True
    ):
        completion_models_public = [
            self.from_completion_model_to_model(
                completion_model=completion_model, show_pricing=show_pricing
            )
            for completion_model in completion_models
        ]

        return protocol.to_paginated_response(completion_models_public)
