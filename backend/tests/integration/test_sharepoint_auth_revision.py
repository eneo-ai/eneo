"""SharePoint token races with real commits between request and response."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from eneo.integration.application.tenant_sharepoint_app_service import (
    SignInReplacedError,
)
from eneo.integration.domain.entities.tenant_sharepoint_app import TenantSharePointApp
from eneo.integration.infrastructure.auth_service.base_auth_service import TokenResponse
from eneo.integration.infrastructure.auth_service.org_token_provider import (
    SharePointCredentialsChangedError,
    SharePointCredentialsInvalidError,
)
from eneo.main.container.container import Container

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _sign_in(container: Container, grant: str) -> TenantSharePointApp:
    user = container.user()
    return await container.tenant_sharepoint_app_service().configure_service_account(
        tenant_id=user.tenant_id,
        created_by=user.id,
        client_id="review-client",
        client_secret="review-secret",
        tenant_domain="test.onmicrosoft.com",
        service_account_email="service@example.com",
        refresh_token=grant,
    )


async def _configure_app(container: Container, secret: str) -> TenantSharePointApp:
    user = container.user()
    return await container.tenant_sharepoint_app_service().configure_tenant_app(
        tenant_id=user.tenant_id,
        created_by=user.id,
        client_id="review-client",
        client_secret=secret,
        tenant_domain="test.onmicrosoft.com",
    )


async def _read_app(container: Container) -> TenantSharePointApp:
    service = container.tenant_sharepoint_app_service()
    app = await service.get_active_app_for_tenant(container.user().tenant_id)
    assert app is not None
    return app


@pytest.mark.parametrize("fallback", [False, True])
async def test_late_rotation_preserves_the_new_sign_in(
    db_container, monkeypatch, fallback
):
    async with db_container() as initial:
        await _sign_in(initial, "original-grant")

    async def respond_after_sign_in(
        app: TenantSharePointApp, *, force_refresh: bool
    ) -> TokenResponse:
        assert app.service_account_refresh_token == "original-grant"
        async with db_container() as admin:
            renewed = await _sign_in(admin, "new-grant")
            assert renewed.id == app.id
        async with db_container() as check:
            assert (await _read_app(check)).service_account_refresh_token == "new-grant"
        if fallback:
            unavailable = MagicMock()
            unavailable.session.side_effect = RuntimeError("no second connection")
            monkeypatch.setattr(
                "eneo.integration.infrastructure.tenant_sharepoint_app_repo_impl.sessionmanager",
                unavailable,
            )
        return TokenResponse(
            access_token="old-access",
            refresh_token="late-rotation",
            expires_in="3600",
            token_type="Bearer",
            scope="offline_access",
        )

    async with db_container() as worker:
        provider = worker.org_token_provider()
        monkeypatch.setattr(
            provider.service_account_auth_service,
            "refresh_access_token",
            respond_after_sign_in,
        )
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(await _read_app(worker), force_refresh=True)

    async with db_container() as reader:
        assert (await _read_app(reader)).service_account_refresh_token == "new-grant"


async def test_late_refusal_preserves_the_verified_configuration(
    db_container, monkeypatch
):
    async with db_container() as initial:
        await _configure_app(initial, "original-secret")

    async def refuse_after_repair(
        app: TenantSharePointApp, *, force_refresh: bool
    ) -> str:
        assert app.client_secret == "original-secret"
        async with db_container() as admin:
            repaired = await _configure_app(admin, "new-secret")
            assert repaired.id == app.id
        async with db_container() as verifier:
            provider = verifier.org_token_provider()
            with monkeypatch.context() as patch:
                patch.setattr(
                    provider.tenant_app_auth_service,
                    "get_access_token",
                    AsyncMock(return_value="new-access"),
                )
                assert await provider.test_connection(await _read_app(verifier)) == (
                    True,
                    None,
                )
        async with db_container() as check:
            assert (await _read_app(check)).auth_status == "ok"
        raise SharePointCredentialsInvalidError("old secret rejected")

    async with db_container() as worker:
        provider = worker.org_token_provider()
        monkeypatch.setattr(
            provider.tenant_app_auth_service,
            "get_access_token",
            refuse_after_repair,
        )
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(await _read_app(worker), force_refresh=True)

    async with db_container() as reader:
        current = await _read_app(reader)
        assert current.client_secret == "new-secret"
        assert current.auth_status == "ok"


async def test_late_rotation_from_the_same_sign_in_cannot_win(
    db_container, monkeypatch
):
    async with db_container() as first:
        await _sign_in(first, "initial")

    async with db_container() as worker:
        older = await _read_app(worker)
        async with db_container() as other:
            provider = other.org_token_provider()
            monkeypatch.setattr(
                provider.service_account_auth_service,
                "refresh_access_token",
                AsyncMock(
                    return_value={"access_token": "a", "refresh_token": "winner"}
                ),
            )
            await provider.get_access_token(await _read_app(other), force_refresh=True)
        provider = worker.org_token_provider()
        monkeypatch.setattr(
            provider.service_account_auth_service,
            "refresh_access_token",
            AsyncMock(return_value={"access_token": "b", "refresh_token": "late"}),
        )
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(older, force_refresh=True)

    async with db_container() as reader:
        assert (await _read_app(reader)).service_account_refresh_token == "winner"


async def test_changed_grant_rejects_success_even_during_health_write_throttle(
    db_container, monkeypatch
):
    async with db_container() as first:
        await _configure_app(first, "original")
    async with db_container() as worker:
        older = await _read_app(worker)
        async with db_container() as admin:
            await _configure_app(admin, "new")
        provider = worker.org_token_provider()
        monkeypatch.setattr(
            provider.tenant_app_auth_service,
            "get_access_token",
            AsyncMock(return_value="old"),
        )
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(older)


async def test_new_sign_in_clears_an_error_but_changing_a_delegated_secret_needs_verification(
    db_container, monkeypatch
):
    async with db_container() as initial:
        first = await _sign_in(initial, "initial")
    async with db_container() as worker:
        provider = worker.org_token_provider()
        monkeypatch.setattr(
            provider.service_account_auth_service,
            "refresh_access_token",
            AsyncMock(side_effect=SharePointCredentialsInvalidError("revoked")),
        )
        with pytest.raises(SharePointCredentialsInvalidError):
            await provider.get_access_token(await _read_app(worker))
    async with db_container() as admin:
        assert (await _read_app(admin)).auth_status == "error"
        second = await _sign_in(admin, "new")
        assert second.auth_status == "ok" and second.last_auth_error is None
        assert second.credential_revision != first.credential_revision
    async with db_container() as admin:
        changed = await _configure_app(admin, "different")
        assert changed.is_service_account()
        assert changed.auth_status == "unknown"
        assert changed.service_account_refresh_token == "new"
    async with db_container() as late:
        with pytest.raises(SignInReplacedError):
            await late.tenant_sharepoint_app_service().configure_service_account(
                tenant_id=first.tenant_id,
                client_id=first.client_id,
                client_secret=first.client_secret,
                tenant_domain=first.tenant_domain,
                refresh_token="late",
                service_account_email="service@example.com",
                created_by=late.user().id,
                expected_revision=second.credential_revision,
            )
    async with db_container() as reader:
        assert (await _read_app(reader)).service_account_refresh_token == "new"
