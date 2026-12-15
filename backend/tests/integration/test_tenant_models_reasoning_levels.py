"""Reasoning levels an administrator sets by hand on a tenant completion model.

Covers POST and PUT under `/api/v1/admin/tenant-models/completion/`. The levels
have to survive the saves of a client that does not know the field: both
frontends send `reasoning` on every save, which refreshes the model's
capability snapshot.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
import sqlalchemy as sa

URL = "/api/v1/admin/tenant-models/completion/"

# A model whose reasoning levels discovery knows. For one it does not know the
# levels are recorded as unknown, not guessed.
KNOWN_MODEL = "gpt-5-mini"


@pytest.fixture
async def default_user(db_container):
    async with db_container() as container:
        user_repo = container.user_repo()
        return await user_repo.get_user_by_email("test@example.com")


@pytest.fixture
async def auth(db_container, patch_auth_service_jwt, default_user):
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(default_user)
        return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def provider_id(db_container, default_user):
    from eneo.database.tables.model_providers_table import ModelProviders

    async with db_container() as container:
        result = await container.session().execute(
            sa.select(ModelProviders.id).where(
                ModelProviders.tenant_id == default_user.tenant_id
            )
        )
        return str(result.scalar_one())


def _payload(provider_id: str, **overrides: object) -> dict[str, object]:
    return {
        "provider_id": provider_id,
        "name": f"own-model-{uuid4().hex[:8]}",
        "display_name": f"Own model {uuid4().hex[:8]}",
        "max_input_tokens": 8000,
        "max_output_tokens": 4096,
        "reasoning": True,
        **overrides,
    }


async def _create(client, auth, provider_id, **overrides: object) -> dict:
    response = await client.post(
        URL, headers=auth, json=_payload(provider_id, **overrides)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _update(client, auth, model_id: str, **body: object) -> dict:
    response = await client.put(f"{URL}{model_id}/", headers=auth, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _levels(model: dict) -> dict:
    return model["supported_model_kwargs"]["reasoning_effort"]


# A snapshot an API client sends whole: a range discovery would not give back.
OWN_TOP_K = {
    "supported": True,
    "control": "slider",
    "minimum": 1,
    "maximum": 5,
    "step": 1,
}
OWN_SNAPSHOT = {"top_k": OWN_TOP_K}


def _top_k(model: dict) -> dict:
    top_k = model["supported_model_kwargs"]["top_k"]
    return {key: top_k[key] for key in OWN_TOP_K}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_levels_set_at_creation_are_stored_in_effort_order(
    client, auth, provider_id
):
    model = await _create(
        client, auth, provider_id, reasoning_effort_options=["high", "none"]
    )

    assert _levels(model)["options"] == ["none", "high"]
    assert _levels(model)["manual"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_levels_outlive_a_save_that_does_not_name_them(client, auth, provider_id):
    model = await _create(
        client, auth, provider_id, reasoning_effort_options=["none", "high"]
    )

    saved = await _update(
        client, auth, model["id"], reasoning=True, vision=True, name=model["name"]
    )

    assert _levels(saved)["options"] == ["none", "high"]
    assert _levels(saved)["manual"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_levels_are_replaced_emptied_and_given_back_to_discovery(
    client, auth, provider_id
):
    model = await _create(client, auth, provider_id, name=KNOWN_MODEL)
    assert _levels(model)["manual"] is False
    discovered = _levels(model)["options"]
    assert discovered

    replaced = await _update(
        client, auth, model["id"], reasoning_effort_options=["xhigh", "low"]
    )
    assert _levels(replaced)["options"] == ["low", "xhigh"]

    emptied = await _update(client, auth, model["id"], reasoning_effort_options=[])
    assert _levels(emptied)["supported"] is False
    assert _levels(emptied)["manual"] is True

    reset = await _update(client, auth, model["id"], reasoning_effort_options=None)
    assert _levels(reset)["options"] == discovered
    assert _levels(reset)["manual"] is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_save_of_the_levels_alone_keeps_the_other_stored_controls(
    client, auth, provider_id
):
    model = await _create(
        client,
        auth,
        provider_id,
        name=KNOWN_MODEL,
        model_kwargs_capabilities=OWN_SNAPSHOT,
    )
    assert _top_k(model) == OWN_TOP_K

    replaced = await _update(
        client, auth, model["id"], reasoning_effort_options=["high"]
    )
    assert _levels(replaced)["options"] == ["high"]
    assert _levels(replaced)["manual"] is True
    assert _top_k(replaced) == OWN_TOP_K

    reset = await _update(client, auth, model["id"], reasoning_effort_options=None)
    assert _levels(reset)["manual"] is False
    assert _levels(reset)["supported"] is True
    assert _top_k(reset) == OWN_TOP_K


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_full_snapshot_wins_over_levels_sent_with_it(client, auth, provider_id):
    """Also for a model that does not reason, where the levels alone are refused."""
    created = await _create(
        client,
        auth,
        provider_id,
        reasoning=False,
        model_kwargs_capabilities=OWN_SNAPSHOT,
        reasoning_effort_options=["low"],
    )
    assert _top_k(created) == OWN_TOP_K
    assert _levels(created)["supported"] is False

    plain = await _create(client, auth, provider_id, reasoning=False)
    updated = await _update(
        client,
        auth,
        plain["id"],
        model_kwargs_capabilities=OWN_SNAPSHOT,
        reasoning_effort_options=["low"],
    )
    assert _top_k(updated) == OWN_TOP_K
    assert _levels(updated)["supported"] is False

    reasons = await _create(client, auth, provider_id)
    overridden = await _update(
        client,
        auth,
        reasons["id"],
        model_kwargs_capabilities=OWN_SNAPSHOT,
        reasoning_effort_options=["high"],
    )
    assert _top_k(overridden) == OWN_TOP_K
    assert _levels(overridden)["manual"] is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_model_that_stops_reasoning_starts_over_with_discovered_levels(
    client, auth, provider_id
):
    model = await _create(
        client,
        auth,
        provider_id,
        name=KNOWN_MODEL,
        reasoning_effort_options=["none"],
    )

    stopped = await _update(client, auth, model["id"], reasoning=False)
    assert _levels(stopped)["supported"] is False

    resumed = await _update(client, auth, model["id"], reasoning=True)
    assert _levels(resumed)["manual"] is False
    assert _levels(resumed)["supported"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_levels_are_refused_without_reasoning_and_for_unknown_names(
    client, auth, provider_id
):
    refused = await client.post(
        URL,
        headers=auth,
        json=_payload(provider_id, reasoning=False, reasoning_effort_options=["low"]),
    )
    assert refused.status_code == 400, refused.text

    model = await _create(client, auth, provider_id)
    stopped = await client.put(
        f"{URL}{model['id']}/",
        headers=auth,
        json={"reasoning": False, "reasoning_effort_options": ["low"]},
    )
    assert stopped.status_code == 400, stopped.text

    unknown = await client.put(
        f"{URL}{model['id']}/",
        headers=auth,
        json={"reasoning_effort_options": ["ultra"]},
    )
    assert unknown.status_code == 422, unknown.text
