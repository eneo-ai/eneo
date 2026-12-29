"""SharePoint token races with real commits between request and response."""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
import sqlalchemy as sa

from eneo.database.tables.integration_table import (
    Integration,
    IntegrationKnowledge,
    UserIntegration,
)
from eneo.database.tables.tenant_sharepoint_app_table import (
    TenantSharePointApp as AppRow,
)
from eneo.integration.domain.entities.tenant_sharepoint_app import TenantSharePointApp
from eneo.integration.domain.repositories.tenant_sharepoint_app_repo import (
    SignInReplacedError,
)
from eneo.integration.infrastructure.auth_service.base_auth_service import TokenResponse
from eneo.integration.infrastructure.auth_service.org_token_provider import (
    SharePointCredentialsChangedError,
    SharePointCredentialsInvalidError,
)
from eneo.integration.infrastructure.auth_service.service_account_auth_service import (
    ServiceAccountAuthService,
    ServiceAccountTokenResult,
)
from eneo.integration.infrastructure.auth_service.tenant_app_auth_service import (
    TenantAppAuthService,
)
from eneo.integration.infrastructure.sharepoint_subscription_service import (
    SharePointSubscriptionService,
)
from eneo.jobs.job_manager import job_manager
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from tests.integration.spaces import test_integration_knowledge_writes as writes

import_spaces = writes.setup

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _sign_in(container: Container, grant: str) -> TenantSharePointApp:
    user = container.user()
    service = container.tenant_sharepoint_app_service()
    existing = await service.get_active_app_for_tenant(user.tenant_id)
    return await service.configure_service_account(
        tenant_id=user.tenant_id,
        expected_revision=existing.credential_revision if existing else None,
        created_by=user.id,
        client_id="review-client",
        client_secret="review-secret",
        tenant_domain="test.onmicrosoft.com",
        service_account_email="service@example.com",
        refresh_token=grant,
    )


async def _configure_app(container: Container, secret: str) -> TenantSharePointApp:
    user = container.user()
    service = container.tenant_sharepoint_app_service()
    existing = await service.get_active_app_for_tenant(user.tenant_id)
    return await service.configure_tenant_app(
        tenant_id=user.tenant_id,
        expected_revision=existing.credential_revision if existing else None,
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


@pytest.mark.parametrize("event", ["cancel", "reconnect"])
async def test_waiting_job_rechecks_the_sign_in_when_the_holder_exits(
    db_container, monkeypatch, event
):
    async with db_container() as first:
        await _sign_in(first, "old")
    started = asyncio.Event()
    release = asyncio.Event()
    grants = []

    async def refresh(self, app):
        grants.append(app.service_account_refresh_token)
        if len(grants) == 1:
            started.set()
            await release.wait()
        return {"access_token": "accepted", "expires_in": "3600"}

    monkeypatch.setattr(ServiceAccountAuthService, "_refresh", refresh)
    async with db_container() as holder, db_container() as other, asyncio.timeout(5):
        old = await _read_app(holder)
        waiting = await _read_app(other)
        first_job = asyncio.create_task(
            holder.org_token_provider().get_access_token(old)
        )
        await started.wait()
        next_job = asyncio.create_task(
            other.org_token_provider().get_access_token(waiting)
        )
        await asyncio.sleep(0)
        try:
            if event == "cancel":
                first_job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first_job
                assert await next_job == "accepted"
                assert grants == ["old", "old"]
            else:
                async with db_container() as admin:
                    await _sign_in(admin, "new")
                # The new sign-in must not queue behind the old one.
                async with db_container() as new:
                    assert (
                        await new.org_token_provider().get_access_token(
                            await _read_app(new)
                        )
                        == "accepted"
                    )
                release.set()
                for job in (first_job, next_job):
                    with pytest.raises(SharePointCredentialsChangedError):
                        await job
                assert grants == ["old", "new"]
        finally:
            release.set()
            await asyncio.gather(first_job, next_job, return_exceptions=True)


async def test_preloaded_jobs_do_not_submit_an_already_rotated_grant(
    db_container, monkeypatch
):
    async with db_container() as first:
        await _sign_in(first, "old")

    grants = []

    async def refresh(self, app):
        grants.append(app.service_account_refresh_token)
        return {
            "access_token": "accepted",
            "refresh_token": "winner",
            "expires_in": "3600",
        }

    monkeypatch.setattr(ServiceAccountAuthService, "_refresh", refresh)
    async with db_container() as a, db_container() as b, db_container() as c:
        # All three jobs read the original version. None waits on a lock.
        jobs = [(job.org_token_provider(), await _read_app(job)) for job in (a, b, c)]
        for provider, app in jobs:
            assert await provider.get_access_token(app) == "accepted"
            assert app.service_account_refresh_token == "winner"
    assert grants == ["old"]


@pytest.mark.parametrize("rotate", [False, True])
async def test_concurrent_forced_refreshes_share_a_new_token(
    db_container, monkeypatch, rotate
):
    async with db_container() as first:
        await _sign_in(first, "old")

    grants = []

    async def refresh(self, app):
        grants.append(app.service_account_refresh_token)
        number = len(grants)
        # Let the other two jobs request a fresh token during this response.
        await asyncio.sleep(0)
        response = {"access_token": f"token-{number}", "expires_in": "3600"}
        if rotate:
            response["refresh_token"] = f"rotation-{number}"
        return response

    monkeypatch.setattr(ServiceAccountAuthService, "_refresh", refresh)
    async with db_container() as a, db_container() as b, db_container() as c:
        assert (
            await a.org_token_provider().get_access_token(await _read_app(a))
            == "token-1"
        )
        jobs = [(job.org_token_provider(), await _read_app(job)) for job in (a, b, c)]
        tokens = await asyncio.gather(
            *(
                provider.get_access_token(app, force_refresh=True)
                for provider, app in jobs
            )
        )
        assert tokens == ["token-2"] * 3
        assert grants == ["old", "rotation-1" if rotate else "old"]
        # Another, later 401 must still request a fresh response.
        assert (
            await a.org_token_provider().access_token_provider(await _read_app(a))()
            == "token-3"
        )


async def test_separate_jobs_reuse_only_the_current_verified_sign_in(
    db_container, monkeypatch
):
    async with db_container() as first:
        await _sign_in(first, "old")
    fetched = []

    async def refresh(self, app):
        fetched.append(app.service_account_refresh_token)
        return {"access_token": f"token-{len(fetched)}", "expires_in": "3600"}

    monkeypatch.setattr(ServiceAccountAuthService, "_refresh", refresh)
    async with db_container() as job:
        old = await _read_app(job)
        assert await job.org_token_provider().get_access_token(old) == "token-1"
    async with db_container() as job:
        provider = job.org_token_provider()
        current = await _read_app(job)
        assert await provider.get_access_token(current) == "token-1"
        assert await provider.access_token_provider(current)() == "token-2"
    async with db_container() as job:
        assert (
            await job.org_token_provider().get_access_token(await _read_app(job))
            == "token-2"
        )
    async with db_container() as admin:
        await _sign_in(admin, "reconnected")
    async with db_container() as job:
        provider = job.org_token_provider()
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(old)
        assert await provider.get_access_token(await _read_app(job)) == "token-3"
    assert fetched == ["old", "old", "reconnected"]


@pytest.mark.parametrize("scenario", ["parallel", "graph_401", "second_rotation"])
async def test_late_rotation_can_only_continue_with_the_winning_grant(
    db_container, monkeypatch, scenario
):
    async with db_container() as first:
        await _sign_in(first, "initial")

    async with db_container() as worker:
        older = await _read_app(worker)
        provider = worker.org_token_provider()
        on_unauthorized = provider.access_token_provider(older)
        async with db_container() as other:
            winner = other.org_token_provider()
            # A different worker process won. It has an independent token cache.
            winner.service_account_auth_service = ServiceAccountAuthService()
            monkeypatch.setattr(
                winner.service_account_auth_service,
                "_refresh",
                AsyncMock(
                    return_value={"access_token": "a", "refresh_token": "winner"}
                ),
            )
            await winner.get_access_token(await _read_app(other), force_refresh=True)

        calls = []

        async def refresh(app):
            calls.append(app.service_account_refresh_token)
            if app.service_account_refresh_token == "initial":
                return {"access_token": "discarded", "refresh_token": "late"}
            assert app.service_account_refresh_token == "winner"
            if scenario == "second_rotation":
                return {"access_token": "accepted", "refresh_token": "new"}
            return {"access_token": "accepted", "expires_in": "3600"}

        monkeypatch.setattr(provider.service_account_auth_service, "_refresh", refresh)
        if scenario != "graph_401":
            assert (
                await provider.get_access_token(older, force_refresh=True) == "accepted"
            )
        else:
            assert await on_unauthorized() == "accepted"
        current = await _read_app(worker)
        assert current.service_account_refresh_token == (
            "new" if scenario == "second_rotation" else "winner"
        )
        assert await provider.get_access_token(current) == "accepted"
        assert calls == (
            ["winner"] if scenario == "graph_401" else ["initial", "winner"]
        )


async def test_rejected_sign_in_stops_an_older_success_from_retrying(
    db_container, monkeypatch
):
    async with db_container() as first:
        await _sign_in(first, "old")
    async with db_container() as worker:
        provider = worker.org_token_provider()
        old = await _read_app(worker)
        async with db_container() as other:
            rejecting = other.org_token_provider()
            monkeypatch.setattr(
                rejecting.service_account_auth_service,
                "_refresh",
                AsyncMock(
                    side_effect=SharePointCredentialsInvalidError("invalid_grant")
                ),
            )
            with pytest.raises(SharePointCredentialsInvalidError):
                await rejecting.get_access_token(await _read_app(other))
        monkeypatch.setattr(
            provider.service_account_auth_service,
            "_refresh",
            AsyncMock(
                return_value={"access_token": "discarded", "refresh_token": "late"}
            ),
        )
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(old)
        current = await _read_app(worker)
        assert current.auth_status == "error"
        assert current.service_account_refresh_token == "old"


async def test_failed_write_cannot_approve_a_replaced_sign_in(
    db_container, monkeypatch
):
    async with db_container() as first:
        await _sign_in(first, "old")
    async with db_container() as worker:
        provider = worker.org_token_provider()
        app = await _read_app(worker)

        async def refresh(app):
            async with db_container() as admin:
                await _sign_in(admin, "reconnected")
            return {"access_token": "before-reconnect", "refresh_token": "rotation"}

        monkeypatch.setattr(provider.service_account_auth_service, "_refresh", refresh)
        monkeypatch.setattr(
            provider.tenant_app_repo,
            "record_auth_outcome",
            AsyncMock(side_effect=TimeoutError()),
        )
        with pytest.raises(SharePointCredentialsChangedError):
            await provider.get_access_token(app, force_refresh=True)
        assert app.service_account_refresh_token == "old"
        assert (await _read_app(worker)).service_account_refresh_token == "reconnected"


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


@pytest.mark.usefixtures("sharepoint_webhook_configured")
@pytest.mark.parametrize("configured", [False, True])
async def test_two_configuration_flows_cannot_replace_one_another(
    db_container, client, admin_user, patch_auth_service_jwt, monkeypatch, configured
):
    """The ordinary configuration dialog can also sign in to a service account."""
    monkeypatch.setattr(
        get_settings(),
        "oauth_callback_url",
        "https://eneo.example/integrations/callback/token/",
    )
    async with db_container() as c:
        c.session().add(
            Integration(
                name="SharePoint test",
                description="SharePoint",
                integration_type="sharepoint",
            )
        )
        revision = None
        if configured:
            revision = str((await _sign_in(c, "initial")).credential_revision)
        token = c.auth_service().create_access_token_for_user(admin_user)
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/v1/admin/sharepoint/service-account/auth"

    async def start() -> str:
        result = await client.post(
            f"{endpoint}/start",
            headers=headers,
            json={
                "client_id": "review-client",
                "client_secret": "review-secret",
                "expected_revision": revision,
                "tenant_domain": "test.onmicrosoft.com",
            },
        )
        assert result.status_code == 200, result.text
        return result.json()["state"]

    first = await start()
    second = await start()
    monkeypatch.setattr(
        ServiceAccountAuthService,
        "exchange_token",
        AsyncMock(
            side_effect=[
                ServiceAccountTokenResult("access", grant, "service@example.com")
                for grant in ("current", "late")
            ]
        ),
    )
    current = await client.post(
        f"{endpoint}/callback",
        headers=headers,
        json={
            "state": second,
            "auth_code": "second",
        },
    )
    assert current.status_code == 201
    delayed = await client.post(
        f"{endpoint}/callback",
        headers=headers,
        json={
            "state": first,
            "auth_code": "first",
        },
    )
    assert delayed.status_code == 409
    async with db_container() as c:
        assert (await _read_app(c)).service_account_refresh_token == "current"


@pytest.mark.usefixtures("sharepoint_webhook_configured")
async def test_slow_client_credentials_check_cannot_replace_a_later_save(
    db_container, client, admin_user, patch_auth_service_jwt, monkeypatch
):
    async with db_container() as c:
        c.session().add(
            Integration(
                name="SharePoint test",
                description="SharePoint",
                integration_type="sharepoint",
            )
        )
        original = await _configure_app(c, "initial")
        token = c.auth_service().create_access_token_for_user(admin_user)

    async def accept_after_repair(self, app):
        async with db_container() as admin:
            await _configure_app(admin, "new-secret")
        return True, None

    monkeypatch.setattr(TenantAppAuthService, "test_credentials", accept_after_repair)
    delayed = await client.post(
        "/api/v1/admin/sharepoint/app",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "client_id": "review-client",
            "client_secret": "late",
            "expected_revision": str(original.credential_revision),
            "tenant_domain": "test.onmicrosoft.com",
        },
    )
    assert delayed.status_code == 409
    async with db_container() as c:
        assert (await _read_app(c)).client_secret == "new-secret"


@pytest.mark.usefixtures("sharepoint_webhook_configured", "app")
@pytest.mark.parametrize(
    "action",
    ["save", "delete", "unversioned_save", "unversioned_delete", "service_account"],
)
async def test_old_dialog_cannot_change_a_replacement(
    db_container,
    client,
    admin_user,
    patch_auth_service_jwt,
    import_spaces,
    monkeypatch,
    action,
):
    """Tab A stays open while another admin replaces the app and imports a library."""
    monkeypatch.setattr(
        TenantAppAuthService, "test_credentials", AsyncMock(return_value=(True, None))
    )
    monkeypatch.setattr(
        TenantAppAuthService, "get_access_token", AsyncMock(return_value="access")
    )
    monkeypatch.setattr(
        SharePointSubscriptionService,
        "ensure_subscription_for_site",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(job_manager, "enqueue", AsyncMock(return_value=None))
    async with db_container() as c:
        token = c.auth_service().create_access_token_for_user(admin_user)
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/v1/admin/sharepoint/app"

    def credentials(client_id: str):
        return {
            "client_id": client_id,
            "tenant_domain": "test.onmicrosoft.com",
            "client_secret": "fixture-only",
        }

    initial = await client.post(endpoint, headers=headers, json=credentials("clientA"))
    assert initial.status_code == 201
    stale = (await client.get(endpoint, headers=headers)).json()
    assert stale["client_id"] == "clientA"
    revision = {"expected_revision": stale["configuration_revision"]}
    assert (
        await client.delete(endpoint, headers=headers, params=revision)
    ).status_code == 200
    new = await client.post(endpoint, headers=headers, json=credentials("clientB"))
    assert new.status_code == 201 and new.json()["id"] != stale["id"]
    new_id = UUID(new.json()["id"])
    async with db_container() as c:
        connection = await c.session().scalar(
            sa.select(UserIntegration).where(UserIntegration.tenant_app_id == new_id)
        )
        assert connection is not None
        (
            source,
            _,
        ) = await c.integration_knowledge_service().create_space_integration_knowledge(
            user_integration_id=connection.id,
            name="New library",
            embedding_model_id=import_spaces.embedding_model,
            space_id=import_spaces.organization_space,
            key="contoso.sharepoint.com,site,web",
            url="https://contoso.sharepoint.com/sites/New",
        )
        sid = source.id

    if action.startswith("unversioned"):
        revision = {}
    if action.endswith("save"):
        body = {
            **revision,
            "client_id": stale["client_id"],
            "tenant_domain": stale["tenant_domain"],
            "client_secret": "new-secret-for-clientA",
        }
        response = await client.post(endpoint, headers=headers, json=body)
    elif action == "service_account":
        monkeypatch.setattr(
            get_settings(),
            "oauth_callback_url",
            "https://eneo.example/integrations/callback/token/",
        )
        response = await client.post(
            "/api/v1/admin/sharepoint/service-account/auth/start",
            headers=headers,
            json={**credentials("clientA"), **revision},
        )
    else:
        response = await client.delete(endpoint, headers=headers, params=revision)
    async with db_container() as c:
        current = await c.session().get(AppRow, new_id)
        source = await c.session().get(IntegrationKnowledge, sid)
        assert current is not None and current.client_id == "clientB"
        assert source is not None
        assert response.status_code == (428 if action == "unversioned_delete" else 409)

    # A fresh confirmation may delete B but must leave personal connections alone.
    removed = await client.delete(
        endpoint,
        headers=headers,
        params={"expected_revision": new.json()["configuration_revision"]},
    )
    assert removed.status_code == 200
    async with db_container() as c:
        assert await c.session().get(IntegrationKnowledge, sid) is None
        assert (
            await c.session().get(UserIntegration, import_spaces.connection) is not None
        )


@pytest.mark.usefixtures("sharepoint_webhook_configured", "app")
async def test_confirmations_follow_configuration_changes_but_not_token_refresh(
    db_container, client, admin_user, patch_auth_service_jwt, import_spaces, monkeypatch
):
    """Health checks and delegated grant rotation must not invalidate an open dialog."""
    monkeypatch.setattr(
        get_settings(),
        "oauth_callback_url",
        "https://eneo.example/integrations/callback/token/",
    )
    async with db_container() as c:
        app = await _sign_in(c, "grant")
        token = c.auth_service().create_access_token_for_user(admin_user)
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/v1/admin/sharepoint/app"
    reauth = "/api/v1/admin/sharepoint/service-account/auth/reauth"
    opened = (await client.get(endpoint, headers=headers)).json()
    revision = {"expected_revision": opened["configuration_revision"]}
    async with db_container() as c:
        current = await _read_app(c)
        current.update_refresh_token("rotated")
        assert await c.tenant_sharepoint_app_repo().record_auth_outcome(
            current, rotated=True
        )

    verify = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(TenantAppAuthService, "test_credentials", verify)
    body = {
        **revision,
        "client_id": opened["client_id"],
        "client_secret": "fresh",
        "tenant_domain": opened["tenant_domain"],
    }
    saved = await client.post(endpoint, headers=headers, json=body)
    assert saved.status_code == 201
    assert saved.json()["id"] == str(app.id)
    assert saved.json()["configuration_revision"] != opened["configuration_revision"]
    assert (await client.post(endpoint, headers=headers, json=body)).status_code == 409
    assert (
        await client.post(reauth, headers=headers, json=revision)
    ).status_code == 409
    assert (
        await client.delete(endpoint, headers=headers, params=revision)
    ).status_code == 409
    verify.assert_awaited_once()
    async with db_container() as c:
        latest = await _read_app(c)
        assert (
            latest.client_secret == "fresh"
            and latest.service_account_refresh_token == "rotated"
        )
