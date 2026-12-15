from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import sqlalchemy as sa

from eneo.audit.infrastructure.audit_log_repo_impl import AuditLogRepositoryImpl
from eneo.database.tables.audit_log_table import AuditLog
from eneo.database.tables.flow_tables import (
    FlowLiveTranscripts,
    FlowRunAuditOutbox,
    FlowRuns,
    FlowRunWebhookDeliveries,
    Flows,
    FlowStepAttempts,
    FlowVersions,
)
from eneo.database.tables.spaces_table import Spaces, SpacesUsers
from eneo.database.tables.tenant_table import Tenants

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("scope", ["organization", "space", "flow"])
async def test_transcript_only_purge_reports_preview_and_audited_deletions(
    client, admin_token, admin_user, published_flow_ids, db_container, scope
) -> None:
    space_id, flow_id = published_flow_ids
    now = datetime.now(timezone.utc)
    ids = []
    async with db_container() as container:
        session = container.session()
        for days in (-4, -3, -2, 1):
            row = FlowLiveTranscripts(
                tenant_id=admin_user.tenant_id,
                user_id=admin_user.id,
                flow_id=flow_id,
                flow_version=1,
                step_id=uuid4(),
                model_id=uuid4(),
                recording_id="recording_123",
                text="Private transcript text",
                segments=None,
                received_audio_seconds=1,
                expires_at=now + timedelta(days=days),
            )
            session.add(row)
            await session.flush()
            ids.append(row.id)

    suffix = {
        "organization": "",
        "space": f"/spaces/{space_id}",
        "flow": f"/flows/{flow_id}",
    }[scope]
    path = f"/api/v1/settings/flow-run-retention-policy{suffix}/purge"
    headers = {"Authorization": f"Bearer {admin_token}"}
    preview = await client.post(path, json={"limit": 2}, headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["candidate_count"] == preview.json()["purged_count"] == 0
    assert preview.json()["transcript_candidate_count"] == 2
    assert preview.json()["transcript_purged_count"] == 0
    async with db_container() as container:
        session = container.session()
        assert set(await session.scalars(sa.select(FlowLiveTranscripts.id))) == set(ids)
        assert (
            await session.scalar(
                sa.select(sa.func.count(AuditLog.id)).where(
                    AuditLog.action == "flow_run_history_purged"
                )
            )
            == 0
        )

    response = await client.post(
        path, json={"dry_run": False, "limit": 2}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        **preview.json(),
        "dry_run": False,
        "transcript_purged_count": 2,
    }
    async with db_container() as container:
        session = container.session()
        assert set(await session.scalars(sa.select(FlowLiveTranscripts.id))) == set(
            ids[2:]
        )
        audit = (
            await session.scalars(
                sa.select(AuditLog).where(AuditLog.action == "flow_run_history_purged")
            )
        ).one()
        assert audit.tenant_id == admin_user.tenant_id
        assert audit.log_metadata == {
            "actor": {
                "type": "user",
                "id": str(admin_user.id),
                "name": admin_user.username,
                "email": admin_user.email,
            },
            "scope": scope,
            "scope_id": str(
                {
                    "organization": admin_user.tenant_id,
                    "space": space_id,
                    "flow": flow_id,
                }[scope]
            ),
            "tenant_id": str(admin_user.tenant_id),
            "space_id": str(space_id) if scope == "space" else None,
            "flow_id": str(flow_id) if scope == "flow" else None,
            "limit": 2,
            "purged_count": 0,
            "purged_run_ids": [],
            "transcript_candidate_count": 2,
            "transcript_purged_count": 2,
            "blocked": preview.json()["blocked"],
        }


async def test_admin_explicit_purge_defaults_to_preview_and_audits_deletion(
    client, admin_token, admin_user, published_flow_ids, db_container
) -> None:
    _, flow_id = published_flow_ids
    old = datetime.now(timezone.utc) - timedelta(days=3)
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(Flows)
            .where(Flows.id == flow_id)
            .values(flow_run_history_retention_days=1)
        )
        run = FlowRuns(
            flow_id=flow_id,
            flow_version=1,
            principal_type="user",
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            trace_id=uuid4(),
            status="completed",
            started_at=old,
            finished_at=old,
            created_at=old,
            updated_at=old,
        )
        session.add(run)
        await session.flush()
        run_id = run.id

    path = "/api/v1/settings/flow-run-retention-policy/purge"
    headers = {"Authorization": f"Bearer {admin_token}"}
    preview = await client.post(path, json={}, headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "dry_run": True,
        "scope": "organization",
        "candidate_count": 1,
        "purged_count": 0,
        "purged_run_ids": [],
        "transcript_candidate_count": 0,
        "transcript_purged_count": 0,
        "blocked": {
            "undelivered_audit": 0,
            "unresolved_webhook": 0,
            "legal_hold": 0,
            "counted_runs": 1,
            "complete": True,
        },
    }
    async with db_container() as container:
        assert await container.session().get(FlowRuns, run_id) is not None
        assert (
            await container.session().scalar(
                sa.select(sa.func.count(AuditLog.id)).where(
                    AuditLog.action == "flow_run_history_purged"
                )
            )
            == 0
        )

    response = await client.post(path, json={"dry_run": False}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {
        **preview.json(),
        "dry_run": False,
        "purged_count": 1,
        "purged_run_ids": [str(run_id)],
    }
    async with db_container() as container:
        assert await container.session().get(FlowRuns, run_id) is None
        audit = (
            await container.session().scalars(
                sa.select(AuditLog).where(AuditLog.action == "flow_run_history_purged")
            )
        ).one()
        assert audit.tenant_id == admin_user.tenant_id
        assert audit.log_metadata == {
            "actor": {
                "type": "user",
                "id": str(admin_user.id),
                "name": admin_user.username,
                "email": admin_user.email,
            },
            "scope": "organization",
            "scope_id": str(admin_user.tenant_id),
            "tenant_id": str(admin_user.tenant_id),
            "space_id": None,
            "flow_id": None,
            "limit": 100,
            "purged_count": 1,
            "purged_run_ids": [str(run_id)],
            "transcript_candidate_count": 0,
            "transcript_purged_count": 0,
            "blocked": preview.json()["blocked"],
        }


@pytest.fixture
async def admin_token(db_container, patch_auth_service_jwt, admin_user):
    async with db_container() as container:
        return container.auth_service().create_access_token_for_user(admin_user)


@pytest.fixture
async def regular_token(
    db_container,
    patch_auth_service_jwt,
    user_factory,
    admin_user,
):
    async with db_container() as container:
        regular_user = await user_factory(
            container.session(),
            tenant_id=admin_user.tenant_id,
        )
        return container.auth_service().create_access_token_for_user(regular_user)


@pytest.fixture
async def admin_is_space_admin(db_container, admin_user, published_flow_ids) -> None:
    """Setting a Flow's time needs the space admin role beside the permission."""
    async with db_container() as container:
        container.session().add(
            SpacesUsers(
                space_id=published_flow_ids[0], user_id=admin_user.id, role="admin"
            )
        )


@pytest.fixture
async def published_flow_ids(db_container, admin_user) -> tuple[object, object]:
    async with db_container() as container:
        session = container.session()
        organization_space_id = await session.scalar(
            sa.select(Spaces.id).where(
                Spaces.tenant_id == admin_user.tenant_id,
                Spaces.user_id.is_(None),
                Spaces.tenant_space_id.is_(None),
            )
        )
        assert organization_space_id is not None
        space = Spaces(
            name=f"Retention policy Space {uuid4()}",
            description="Flow retention is independent from conversation retention.",
            tenant_id=admin_user.tenant_id,
            user_id=None,
            tenant_space_id=organization_space_id,
            security_classification_id=None,
            data_retention_days=7,
        )
        session.add(space)
        await session.flush()
        flow = Flows(
            name=f"Published retention policy Flow {uuid4()}",
            description="Published definition remains immutable.",
            tenant_id=admin_user.tenant_id,
            space_id=space.id,
            created_by_user_id=admin_user.id,
            owner_user_id=admin_user.id,
            published_version=None,
            metadata_json=None,
            flow_run_history_retention_days=None,
        )
        session.add(flow)
        await session.flush()
        session.add(
            FlowVersions(
                flow_id=flow.id,
                version=1,
                tenant_id=admin_user.tenant_id,
                definition_checksum=f"retention-policy-{uuid4()}",
                definition_json={"schema_version": 1, "steps": []},
            )
        )
        await session.flush()
        flow.published_version = 1
        await session.flush()
        return space.id, flow.id


async def test_admin_replaces_and_clears_the_flow_time_under_the_space_cap(
    client,
    admin_token,
    regular_token,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
    admin_user,
) -> None:
    _, flow_id = published_flow_ids
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    regular_headers = {"Authorization": f"Bearer {regular_token}"}
    flow_path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"

    flow_response = await client.put(
        flow_path, json={"policy": {"days": 3}}, headers=admin_headers
    )
    assert flow_response.status_code == 200, flow_response.text
    assert flow_response.json() == {
        "scope": "flow",
        "scope_id": str(flow_id),
        "local_policy": {"days": 3},
        "inherited_policy": {"days": 7},
        "effective": {
            "state": "configured",
            "effective_days": 3,
            "source": "flow",
            "contributors": {"space": {"days": 7}, "flow": {"days": 3}},
        },
        "input_files": None,
    }
    unchanged = await client.put(
        flow_path, json={"policy": {"days": 3}}, headers=admin_headers
    )
    assert unchanged.status_code == 200, unchanged.text

    clear_response = await client.put(
        flow_path, json={"policy": None}, headers=admin_headers
    )
    assert clear_response.status_code == 200, clear_response.text
    cleared = clear_response.json()
    assert cleared["local_policy"] is None
    assert cleared["effective"]["effective_days"] == 7
    assert cleared["effective"]["source"] == "space"

    forbidden_get = await client.get(flow_path, headers=regular_headers)
    forbidden_put = await client.put(
        flow_path, json={"policy": {"days": 3}}, headers=regular_headers
    )
    assert forbidden_get.status_code == 403, forbidden_get.text
    assert forbidden_put.status_code == 403, forbidden_put.text

    async with db_container() as container:
        audit_rows = list(
            (
                await container.session().execute(
                    sa.select(
                        AuditLog.actor_id,
                        AuditLog.entity_type,
                        AuditLog.entity_id,
                        AuditLog.log_metadata,
                    )
                    .where(AuditLog.tenant_id == admin_user.tenant_id)
                    .where(AuditLog.action == "flow_run_retention_policy_changed")
                    .order_by(AuditLog.timestamp.asc())
                )
            ).all()
        )
    assert len(audit_rows) == 2
    assert all(row.actor_id == admin_user.id for row in audit_rows)
    assert audit_rows[-1].entity_type == "flow"
    assert audit_rows[-1].entity_id == flow_id
    assert audit_rows[-1].log_metadata == {
        "actor": {
            "type": "user",
            "id": str(admin_user.id),
            "name": admin_user.username,
            "email": admin_user.email,
        },
        "scope": "flow",
        "scope_id": str(flow_id),
        "previous_local_policy": {"days": 3},
        "new_local_policy": None,
        "effective_policy": {"days": 7},
        "effective_source": "space",
    }


async def test_partial_or_automatic_policy_is_rejected_without_mutation(
    client,
    admin_token,
    published_flow_ids,
) -> None:
    _, flow_id = published_flow_ids
    headers = {"Authorization": f"Bearer {admin_token}"}
    path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"

    for policy in ({}, {"mode": "automatic", "days": 3}, {"days": 0}):
        response = await client.put(path, json={"policy": policy}, headers=headers)
        assert response.status_code == 422, response.text

    current = await client.get(path, headers=headers)
    assert current.status_code == 200, current.text
    assert current.json()["local_policy"] is None


async def test_admin_discovers_non_member_spaces_and_flows_for_retention(
    client,
    admin_token,
    regular_token,
    published_flow_ids,
    db_container,
    admin_user,
) -> None:
    space_id, flow_id = published_flow_ids
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    regular_headers = {"Authorization": f"Bearer {regular_token}"}
    root_path = "/api/v1/settings/flow-run-retention-policy/targets/spaces"

    spaces_response = await client.get(
        f"{root_path}?limit=200&offset=0",
        headers=admin_headers,
    )
    assert spaces_response.status_code == 200, spaces_response.text
    assert str(space_id) in {item["id"] for item in spaces_response.json()["items"]}

    flows_response = await client.get(
        f"{root_path}/{space_id}/flows?limit=200&offset=0",
        headers=admin_headers,
    )
    assert flows_response.status_code == 200, flows_response.text
    assert flows_response.json() == {
        "items": [
            {
                "id": str(flow_id),
                "space_id": str(space_id),
                "name": flows_response.json()["items"][0]["name"],
                "retired": False,
                "held": False,
            }
        ],
        "count": 1,
        "has_more": False,
    }

    forbidden = await client.get(root_path, headers=regular_headers)
    assert forbidden.status_code == 403, forbidden.text

    async with db_container() as container:
        personal_space_id = await container.session().scalar(
            sa.select(Spaces.id).where(
                Spaces.tenant_id == admin_user.tenant_id,
                Spaces.user_id == admin_user.id,
            )
        )
        if personal_space_id is None:
            personal_space = Spaces(
                name=f"Personal retention target {uuid4()}",
                tenant_id=admin_user.tenant_id,
                user_id=admin_user.id,
            )
            container.session().add(personal_space)
            await container.session().flush()
            personal_space_id = personal_space.id

    personal_flow_targets = await client.get(
        f"{root_path}/{personal_space_id}/flows",
        headers=admin_headers,
    )
    assert personal_flow_targets.status_code == 404, personal_flow_targets.text


async def test_the_space_purge_accepts_a_personal_space(
    client, admin_token, admin_user, db_container
) -> None:
    """The purge has always taken any space of the organisation. Mutant: the
    lookup keeps only shared spaces, so a personal space answers 404."""
    async with db_container() as container:
        personal_space = Spaces(
            name=f"Personal purge target {uuid4()}",
            tenant_id=admin_user.tenant_id,
            user_id=admin_user.id,
        )
        container.session().add(personal_space)
        await container.session().flush()
        personal_space_id = personal_space.id

    preview = await client.post(
        f"/api/v1/settings/flow-run-retention-policy/spaces/{personal_space_id}/purge",
        json={},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["dry_run"] is True
    assert preview.json()["scope"] == "space"
    assert preview.json()["candidate_count"] == 0


async def test_deleted_flow_with_history_stays_under_retention_administration(
    client,
    admin_token,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
    admin_user,
) -> None:
    space_id, flow_id = published_flow_ids
    headers = {"Authorization": f"Bearer {admin_token}"}
    root_path = "/api/v1/settings/flow-run-retention-policy"
    old = datetime.now(timezone.utc) - timedelta(days=3)
    async with db_container() as container:
        session = container.session()
        run = FlowRuns(
            flow_id=flow_id,
            flow_version=1,
            principal_type="user",
            principal_user_id=admin_user.id,
            tenant_id=admin_user.tenant_id,
            trace_id=uuid4(),
            status="completed",
            started_at=old,
            finished_at=old,
            created_at=old,
            updated_at=old,
        )
        session.add(run)
        without_runs = Flows(
            name=f"Deleted Flow without runs {uuid4()}",
            tenant_id=admin_user.tenant_id,
            space_id=space_id,
            created_by_user_id=admin_user.id,
            owner_user_id=admin_user.id,
            deleted_at=datetime.now(timezone.utc),
        )
        session.add(without_runs)
        await session.flush()
        run_id = run.id
        await session.execute(
            sa.update(Flows)
            .where(Flows.id == flow_id)
            .values(deleted_at=datetime.now(timezone.utc))
        )

    targets = await client.get(
        f"{root_path}/targets/spaces/{space_id}/flows", headers=headers
    )
    assert targets.status_code == 200, targets.text
    assert [(item["id"], item["retired"]) for item in targets.json()["items"]] == [
        (str(flow_id), True)
    ]

    flow_path = f"{root_path}/flows/{flow_id}"
    current = await client.get(flow_path, headers=headers)
    assert current.status_code == 200, current.text
    assert current.json()["local_policy"] is None
    replaced = await client.put(
        flow_path, json={"policy": {"days": 1}}, headers=headers
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["local_policy"] == {"days": 1}
    preview = await client.post(f"{flow_path}/purge", json={}, headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["candidate_count"] == 1
    purged = await client.post(
        f"{flow_path}/purge", json={"dry_run": False}, headers=headers
    )
    assert purged.status_code == 200, purged.text
    assert purged.json()["purged_run_ids"] == [str(run_id)]

    # With its history gone, the deleted Flow leaves the target list.
    emptied = await client.get(
        f"{root_path}/targets/spaces/{space_id}/flows", headers=headers
    )
    assert emptied.status_code == 200, emptied.text
    assert emptied.json()["items"] == []


async def test_required_audit_failure_rolls_back_policy_change(
    client,
    admin_token,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, flow_id = published_flow_ids
    headers = {"Authorization": f"Bearer {admin_token}"}
    path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"

    async def fail_audit_insert(
        _repository: AuditLogRepositoryImpl,
        _audit_log: object,
    ) -> object:
        raise RuntimeError("forced retention audit failure")

    monkeypatch.setattr(AuditLogRepositoryImpl, "create", fail_audit_insert)

    with pytest.raises(RuntimeError, match="forced retention audit failure"):
        await client.put(
            path,
            json={"policy": {"days": 3}},
            headers=headers,
        )

    async with db_container() as container:
        stored = await container.session().scalar(
            sa.select(Flows.flow_run_history_retention_days).where(Flows.id == flow_id)
        )
    assert stored is None


async def test_foreign_tenant_targets_are_not_visible_or_mutable(
    client,
    admin_token,
    admin_user,
    db_container,
) -> None:
    async with db_container() as container:
        session = container.session()
        foreign_tenant = Tenants(
            name=f"Foreign retention tenant {uuid4()}",
            state="active",
            quota_limit=1_000_000,
        )
        session.add(foreign_tenant)
        await session.flush()
        foreign_space = Spaces(
            name=f"Foreign retention Space {uuid4()}",
            description=None,
            tenant_id=foreign_tenant.id,
            user_id=None,
            tenant_space_id=None,
            security_classification_id=None,
            data_retention_days=None,
        )
        session.add(foreign_space)
        await session.flush()
        foreign_flow = Flows(
            name=f"Foreign retention Flow {uuid4()}",
            description=None,
            tenant_id=foreign_tenant.id,
            space_id=foreign_space.id,
            created_by_user_id=None,
            owner_user_id=None,
            published_version=None,
            metadata_json=None,
            flow_run_history_retention_days=None,
        )
        session.add(foreign_flow)
        await session.flush()
        foreign_space_id = foreign_space.id
        foreign_flow_id = foreign_flow.id

    headers = {"Authorization": f"Bearer {admin_token}"}
    root_path = "/api/v1/settings/flow-run-retention-policy"
    paths = [
        f"{root_path}/flows/{foreign_flow_id}",
        f"{root_path}/targets/spaces/{foreign_space_id}/flows",
    ]
    for path in paths:
        response = await client.get(path, headers=headers)
        assert response.status_code == 404, (path, response.text)

    response = await client.put(
        f"{root_path}/flows/{foreign_flow_id}",
        json={"policy": {"days": 3}},
        headers=headers,
    )
    assert response.status_code == 404, response.text

    targets_response = await client.get(
        f"{root_path}/targets/spaces?limit=200&offset=0",
        headers=headers,
    )
    assert targets_response.status_code == 200, targets_response.text
    assert str(foreign_space_id) not in {
        item["id"] for item in targets_response.json()["items"]
    }

    async with db_container() as container:
        foreign_policy = await container.session().scalar(
            sa.select(Flows.flow_run_history_retention_days).where(
                Flows.id == foreign_flow_id
            )
        )
        new_audits = await container.session().scalar(
            sa.select(sa.func.count(AuditLog.id))
            .where(AuditLog.tenant_id == admin_user.tenant_id)
            .where(AuditLog.action == "flow_run_retention_policy_changed")
        )
    assert foreign_policy is None
    assert new_audits == 0


@pytest.fixture
async def purge_history(db_container, admin_user, published_flow_ids, user_factory):
    space_id, flow_id = published_flow_ids
    old = datetime.now(timezone.utc) - timedelta(days=3)
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(Spaces).where(Spaces.id == space_id).values(data_retention_days=1)
        )

        async def add_flow(tenant_id, target_space_id):
            flow = Flows(
                name=f"Purge scope {uuid4()}",
                tenant_id=tenant_id,
                space_id=target_space_id,
            )
            session.add(flow)
            await session.flush()
            session.add(
                FlowVersions(
                    flow_id=flow.id,
                    version=1,
                    tenant_id=tenant_id,
                    definition_checksum=str(uuid4()),
                    definition_json={"schema_version": 1, "steps": []},
                )
            )
            await session.flush()
            return flow.id

        async def add_run(
            target_flow_id,
            tenant_id=admin_user.tenant_id,
            user_id=admin_user.id,
            status="completed",
        ):
            run = FlowRuns(
                flow_id=target_flow_id,
                flow_version=1,
                tenant_id=tenant_id,
                principal_type="user",
                principal_user_id=user_id,
                trace_id=uuid4(),
                status=status,
                execution_heartbeat_at=old if status == "running" else None,
                started_at=old,
                finished_at=old if status == "completed" else None,
                created_at=old,
                updated_at=old,
            )
            session.add(run)
            await session.flush()
            return run

        first = await add_run(flow_id)
        second = await add_run(flow_id)
        sibling_flow_id = await add_flow(admin_user.tenant_id, space_id)
        sibling = await add_run(sibling_flow_id)
        parent_space_id = await session.scalar(
            sa.select(Spaces.tenant_space_id).where(Spaces.id == space_id)
        )
        other_space = Spaces(
            name="Other purge scope",
            tenant_id=admin_user.tenant_id,
            tenant_space_id=parent_space_id,
            data_retention_days=1,
        )
        session.add(other_space)
        await session.flush()
        outside_flow_id = await add_flow(admin_user.tenant_id, other_space.id)
        outside = await add_run(outside_flow_id)
        running = await add_run(flow_id, status="running")
        audit_run = await add_run(flow_id)
        session.add(
            FlowRunAuditOutbox(
                tenant_id=admin_user.tenant_id,
                flow_id=flow_id,
                flow_run_id=audit_run.id,
                run_revision=1,
                description="flow_run_completed:executor_completed",
                action="flow_run_completed",
                entity_type="flow_run",
                entity_id=audit_run.id,
                actor_id=admin_user.id,
                actor_type="user",
                source="executor_completed",
                target_status="completed",
                delivery_status="pending",
            )
        )
        webhook_run = await add_run(flow_id)
        step_id = uuid4()
        session.add(
            FlowStepAttempts(
                flow_run_id=webhook_run.id,
                flow_id=flow_id,
                tenant_id=admin_user.tenant_id,
                step_id=step_id,
                step_order=1,
                attempt_no=1,
                status="completed",
                started_at=old,
                finished_at=old,
            )
        )
        await session.flush()
        session.add(
            FlowRunWebhookDeliveries(
                tenant_id=admin_user.tenant_id,
                flow_id=flow_id,
                flow_run_id=webhook_run.id,
                step_id=step_id,
                step_order=1,
                attempt_no=1,
                idempotency_key=str(uuid4()),
                payload_ref="payload",
                delivery_status="pending",
            )
        )
        foreign_tenant = Tenants(
            name=f"Purge isolation {uuid4()}",
            state="active",
            quota_limit=1_000_000,
        )
        session.add(foreign_tenant)
        await session.flush()
        foreign_user = await user_factory(session, tenant_id=foreign_tenant.id)
        foreign_space = Spaces(
            name="Foreign purge scope",
            tenant_id=foreign_tenant.id,
            data_retention_days=1,
        )
        session.add(foreign_space)
        await session.flush()
        foreign_flow_id = await add_flow(foreign_tenant.id, foreign_space.id)
        foreign = await add_run(foreign_flow_id, foreign_tenant.id, foreign_user.id)
        foreign_running = await add_run(
            foreign_flow_id, foreign_tenant.id, foreign_user.id, status="running"
        )
        await session.flush()
        return {
            "space_id": space_id,
            "flow_id": flow_id,
            "foreign_space_id": foreign_space.id,
            "foreign_flow_id": foreign_flow_id,
            "eligible": {
                "organization": {first.id, second.id, sibling.id, outside.id},
                "space": {first.id, second.id, sibling.id},
                "flow": {first.id, second.id},
            },
            "retained": {
                running.id,
                audit_run.id,
                webhook_run.id,
                foreign.id,
                foreign_running.id,
            },
        }


@pytest.mark.parametrize("scope", ["organization", "space", "flow"])
async def test_purge_is_scoped_bounded_and_reports_blocked_runs(
    client, admin_token, db_container, purge_history, scope
):
    root = "/api/v1/settings/flow-run-retention-policy"
    suffix = (
        "" if scope == "organization" else f"/{scope}s/{purge_history[f'{scope}_id']}"
    )
    path = f"{root}{suffix}/purge"
    headers = {"Authorization": f"Bearer {admin_token}"}
    preview = await client.post(path, json={"limit": 1}, headers=headers)
    assert preview.status_code == 200, preview.text
    blocked = {
        "undelivered_audit": 1,
        "unresolved_webhook": 1,
        "legal_hold": 0,
        "counted_runs": {"organization": 6, "space": 5, "flow": 4}[scope],
        "complete": True,
    }
    assert preview.json()["candidate_count"] == 1
    assert preview.json()["blocked"] == blocked
    expected = purge_history["eligible"][scope]
    all_run_ids = purge_history["eligible"]["organization"] | purge_history["retained"]
    async with db_container() as container:
        stored = set((await container.session().scalars(sa.select(FlowRuns.id))).all())
        assert all_run_ids <= stored
    purged = set()
    for index in range(len(expected)):
        response = await client.post(
            path, json={"dry_run": False, "limit": 1}, headers=headers
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["scope"] == scope
        assert result["candidate_count"] == result["purged_count"] == 1
        assert result["blocked"] == {
            **blocked,
            "counted_runs": blocked["counted_runs"] - index,
        }
        purged.update(result["purged_run_ids"])
    assert purged == {str(run_id) for run_id in expected}
    empty = await client.post(path, json={"dry_run": False}, headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["candidate_count"] == empty.json()["purged_count"] == 0
    assert empty.json()["blocked"] == {
        **blocked,
        "counted_runs": blocked["counted_runs"] - len(expected),
    }
    async with db_container() as container:
        stored = set((await container.session().scalars(sa.select(FlowRuns.id))).all())
        assert stored == all_run_ids - expected
        audits = (
            await container.session().scalars(
                sa.select(AuditLog).where(AuditLog.action == "flow_run_history_purged")
            )
        ).all()
        assert len(audits) == len(expected) + 1
        for audit in audits:
            assert audit.log_metadata["scope"] == scope
            assert audit.log_metadata["scope_id"] == str(
                audit.tenant_id
                if scope == "organization"
                else purge_history[f"{scope}_id"]
            )
            assert {
                key: value
                for key, value in audit.log_metadata["blocked"].items()
                if key != "counted_runs"
            } == {key: value for key, value in blocked.items() if key != "counted_runs"}
        assert {
            audit.log_metadata["blocked"]["counted_runs"] for audit in audits
        } == set(
            range(blocked["counted_runs"] - len(expected), blocked["counted_runs"] + 1)
        )


async def test_purge_requires_admin_and_hides_foreign_scopes(
    client, regular_token, admin_token, db_container, purge_history
):
    root = "/api/v1/settings/flow-run-retention-policy"
    for suffix in (
        "",
        f"/spaces/{purge_history['space_id']}",
        f"/flows/{purge_history['flow_id']}",
    ):
        response = await client.post(
            f"{root}{suffix}/purge",
            json={"dry_run": False},
            headers={"Authorization": f"Bearer {regular_token}"},
        )
        assert response.status_code == 403, response.text
    for scope in ("space", "flow"):
        response = await client.post(
            f"{root}/{scope}s/{purge_history[f'foreign_{scope}_id']}/purge",
            json={"dry_run": False},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert response.status_code == 404, response.text
    async with db_container() as container:
        assert (
            await container.session().scalar(
                sa.select(sa.func.count(AuditLog.id)).where(
                    AuditLog.action == "flow_run_history_purged"
                )
            )
            == 0
        )
        assert set(
            (await container.session().scalars(sa.select(FlowRuns.id))).all()
        ) == (purge_history["eligible"]["organization"] | purge_history["retained"])


async def test_purge_audit_failure_rolls_back_deleted_history(
    client, admin_token, db_container, purge_history, monkeypatch
):
    async def fail_audit_insert(_repository, _audit_log):
        raise RuntimeError("forced purge audit failure")

    monkeypatch.setattr(AuditLogRepositoryImpl, "create", fail_audit_insert)
    with pytest.raises(RuntimeError, match="forced purge audit failure"):
        await client.post(
            "/api/v1/settings/flow-run-retention-policy/purge",
            json={"dry_run": False},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
    async with db_container() as container:
        assert set(
            (await container.session().scalars(sa.select(FlowRuns.id))).all()
        ) == (purge_history["eligible"]["organization"] | purge_history["retained"])
        assert (
            await container.session().scalar(
                sa.select(sa.func.count(AuditLog.id)).where(
                    AuditLog.action == "flow_run_history_purged"
                )
            )
            == 0
        )


async def test_concurrent_purges_audit_only_their_own_deleted_runs(
    db_container, purge_history
):
    async with db_container() as first_container:
        first = (
            await first_container.flow_run_retention_policy_service().purge_due_history(
                dry_run=False, limit=1
            )
        )
        async with db_container() as second_container:
            second = await second_container.flow_run_retention_policy_service().purge_due_history(
                dry_run=False, limit=1
            )
    assert first.purged_count == second.purged_count == 1
    assert set(first.purged_run_ids).isdisjoint(second.purged_run_ids)
    expected = set(first.purged_run_ids) | set(second.purged_run_ids)
    assert expected <= purge_history["eligible"]["organization"]
    async with db_container() as container:
        audits = (
            await container.session().scalars(
                sa.select(AuditLog).where(AuditLog.action == "flow_run_history_purged")
            )
        ).all()
        assert len(audits) == 2
        assert {
            run_id
            for audit in audits
            for run_id in audit.log_metadata["purged_run_ids"]
        } == {str(run_id) for run_id in expected}
        assert not expected & set(
            (await container.session().scalars(sa.select(FlowRuns.id))).all()
        )


@pytest.mark.parametrize("extra_run", [False, True])
async def test_purge_diagnostics_count_only_the_window_and_report_completeness(
    client, admin_token, admin_user, db_container, purge_history, extra_run
):
    old = datetime.now(timezone.utc) - timedelta(days=4)
    async with db_container() as container:
        session = container.session()
        session.add_all(
            [
                FlowRuns(
                    flow_id=purge_history["flow_id"],
                    flow_version=1,
                    tenant_id=admin_user.tenant_id,
                    principal_type="user",
                    principal_user_id=admin_user.id,
                    trace_id=uuid4(),
                    status="completed",
                    started_at=old,
                    finished_at=old,
                    created_at=old,
                    updated_at=old,
                )
                for _ in range(494)
            ]
        )
        if extra_run:
            newest = datetime.now(timezone.utc) - timedelta(days=2)
            session.add(
                FlowRuns(
                    flow_id=purge_history["flow_id"],
                    flow_version=1,
                    tenant_id=admin_user.tenant_id,
                    principal_type="user",
                    principal_user_id=admin_user.id,
                    trace_id=uuid4(),
                    status="completed",
                    started_at=newest,
                    finished_at=newest,
                    created_at=newest,
                    updated_at=newest,
                )
            )

    response = await client.post(
        "/api/v1/settings/flow-run-retention-policy/purge",
        json={"limit": 1},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["candidate_count"] == 1
    assert response.json()["blocked"] == {
        "undelivered_audit": 1,
        "unresolved_webhook": 1,
        "legal_hold": 0,
        "counted_runs": 500,
        "complete": not extra_run,
    }


async def test_a_flow_time_longer_than_the_space_is_refused_with_the_cap(
    client, admin_token, published_flow_ids, admin_is_space_admin, db_container
) -> None:
    """The published Space keeps 7 days. Mutants: a longer time is saved; the
    refusal names no cap; an equal or shorter time is refused; a Space without
    a time caps the Flow anyway."""
    space_id, flow_id = published_flow_ids
    headers = {"Authorization": f"Bearer {admin_token}"}
    path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"

    refused = await client.put(path, json={"policy": {"days": 10}}, headers=headers)
    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "retention_exceeds_space"
    assert refused.json()["eneo_error_code"] == 9086
    assert refused.json()["context"] == {"cap_days": 7, "cap_origin": "space"}
    async with db_container() as container:
        assert (
            await container.session().scalar(
                sa.select(Flows.flow_run_history_retention_days).where(
                    Flows.id == flow_id
                )
            )
            is None
        )

    for days in (7, 3):
        saved = await client.put(path, json={"policy": {"days": days}}, headers=headers)
        assert saved.status_code == 200, saved.text
        assert saved.json()["local_policy"] == {"days": days}

    async with db_container() as container:
        await container.session().execute(
            sa.update(Spaces)
            .where(Spaces.id == space_id)
            .values(data_retention_days=None)
        )
    uncapped = await client.put(path, json={"policy": {"days": 400}}, headers=headers)
    assert uncapped.status_code == 200, uncapped.text
    assert uncapped.json()["effective"]["effective_days"] == 400


async def test_a_longer_flow_time_stored_before_the_cap_is_refused_on_a_resend(
    client, admin_token, published_flow_ids, admin_is_space_admin, db_container
) -> None:
    """Mutant: only a changed value is checked, so an old client keeps
    resending a time its Space no longer allows."""
    _, flow_id = published_flow_ids
    async with db_container() as container:
        await container.session().execute(
            sa.update(Flows)
            .where(Flows.id == flow_id)
            .values(flow_run_history_retention_days=10)
        )
    response = await client.put(
        f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        json={"policy": {"days": 10}},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["context"] == {"cap_days": 7, "cap_origin": "space"}


async def _input_file_hours(db_container, flow_id) -> int | None:
    async with db_container() as container:
        return await container.session().scalar(
            sa.select(Flows.flow_run_input_file_retention_hours).where(
                Flows.id == flow_id
            )
        )


async def test_the_time_for_uploaded_files_is_set_cleared_and_logged(
    client,
    admin_token,
    regular_token,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
    admin_user,
) -> None:
    """The time is the Flow's alone and leaves the run's time as it is.
    Mutants: the same time saved twice is logged twice; clearing logs nothing;
    a person without the permission saves it."""
    _, flow_id = published_flow_ids
    headers = {"Authorization": f"Bearer {admin_token}"}
    flow_path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"
    path = f"{flow_path}/input-files"

    saved = await client.put(path, json={"input_files": {"hours": 70}}, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["input_files"] == {"hours": 70}
    assert saved.json()["local_policy"] is None
    assert saved.json()["effective"]["effective_days"] == 7
    again = await client.put(path, json={"input_files": {"hours": 70}}, headers=headers)
    assert again.status_code == 200, again.text

    # The run's time is saved on its own and does not clear the files' time.
    run_time = await client.put(
        flow_path, json={"policy": {"days": 5}}, headers=headers
    )
    assert run_time.status_code == 200, run_time.text
    assert run_time.json()["input_files"] == {"hours": 70}
    read = await client.get(flow_path, headers=headers)
    assert read.json()["input_files"] == {"hours": 70}
    # The flow itself says it, to everyone who may read the flow.
    flow = await client.get(f"/api/v1/flows/{flow_id}/", headers=headers)
    assert flow.status_code == 200, flow.text
    assert flow.json()["run_input_file_retention_hours"] == 70
    assert "flow_run_input_file_retention_hours" not in flow.json()

    refused = await client.put(
        path,
        json={"input_files": {"hours": 1}},
        headers={"Authorization": f"Bearer {regular_token}"},
    )
    assert refused.status_code == 403, refused.text
    assert await _input_file_hours(db_container, flow_id) == 70

    cleared = await client.put(path, json={"input_files": None}, headers=headers)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["input_files"] is None
    assert await _input_file_hours(db_container, flow_id) is None

    async with db_container() as container:
        rows = list(
            (
                await container.session().execute(
                    sa.select(AuditLog.entity_type, AuditLog.log_metadata)
                    .where(AuditLog.action == "flow_run_retention_policy_changed")
                    .where(AuditLog.entity_id == flow_id)
                    .order_by(AuditLog.timestamp.asc())
                )
            ).all()
        )
    changes = [
        (
            row.entity_type,
            row.log_metadata["scope"],
            row.log_metadata["scope_id"],
            row.log_metadata["previous_value"],
            row.log_metadata["new_value"],
        )
        for row in rows
        if row.log_metadata.get("setting") == "input_file_retention_hours"
    ]
    assert changes == [
        ("flow", "flow", str(flow_id), None, 70),
        ("flow", "flow", str(flow_id), 70, None),
    ]


async def test_the_time_for_uploaded_files_is_at_most_the_time_of_the_run(
    client, admin_token, published_flow_ids, admin_is_space_admin, db_container
) -> None:
    """The published Space keeps 7 days, which is 168 hours. Mutants: a longer
    time is saved; the time of the run itself is refused; the Flow's own
    shorter time does not lower the cap; a run without a time caps the files."""
    space_id, flow_id = published_flow_ids
    headers = {"Authorization": f"Bearer {admin_token}"}
    flow_path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"
    path = f"{flow_path}/input-files"

    refused = await client.put(
        path, json={"input_files": {"hours": 169}}, headers=headers
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "retention_exceeds_space"
    assert refused.json()["context"] == {"cap_days": 7, "cap_origin": "space"}
    assert await _input_file_hours(db_container, flow_id) is None

    equal = await client.put(
        path, json={"input_files": {"hours": 168}}, headers=headers
    )
    assert equal.status_code == 200, equal.text

    shorter_run = await client.put(
        flow_path, json={"policy": {"days": 2}}, headers=headers
    )
    assert shorter_run.status_code == 200, shorter_run.text
    over_the_flow = await client.put(
        path, json={"input_files": {"hours": 49}}, headers=headers
    )
    assert over_the_flow.status_code == 400, over_the_flow.text
    assert over_the_flow.json()["context"] == {"cap_days": 2, "cap_origin": "flow"}
    assert await _input_file_hours(db_container, flow_id) == 168

    async with db_container() as container:
        await container.session().execute(
            sa.update(Spaces)
            .where(Spaces.id == space_id)
            .values(data_retention_days=None)
        )
        await container.session().execute(
            sa.update(Flows)
            .where(Flows.id == flow_id)
            .values(flow_run_history_retention_days=None)
        )
    uncapped = await client.put(
        path, json={"input_files": {"hours": 2000}}, headers=headers
    )
    assert uncapped.status_code == 200, uncapped.text
    assert uncapped.json()["input_files"] == {"hours": 2000}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"input_files": {}},
        {"input_files": {"hours": 0}},
        {"input_files": {"hours": 61321}},
        {"input_files": {"hours": 1.5}},
        {"input_files": {"days": 3}},
        {"input_files": {"hours": 70}, "policy": {"days": 3}},
    ],
)
async def test_a_time_for_uploaded_files_outside_its_form_changes_nothing(
    client, admin_token, published_flow_ids, admin_is_space_admin, db_container, body
) -> None:
    _, flow_id = published_flow_ids
    response = await client.put(
        f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files",
        json=body,
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 422, response.text
    assert await _input_file_hours(db_container, flow_id) is None


async def test_only_who_sets_the_time_of_the_run_sets_the_time_for_its_files(
    client, admin_token, published_flow_ids, db_container
) -> None:
    """Without the space admin role the permission alone does not reach."""
    _, flow_id = published_flow_ids
    response = await client.put(
        f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files",
        json={"input_files": {"hours": 70}},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "forbidden_action"
    assert await _input_file_hours(db_container, flow_id) is None


async def _flow_audits(db_container, flow_id) -> int:
    async with db_container() as container:
        return len(
            (
                await container.session().scalars(
                    sa.select(AuditLog.id)
                    .where(AuditLog.action == "flow_run_retention_policy_changed")
                    .where(AuditLog.entity_id == flow_id)
                )
            ).all()
        )


async def _flow_days(db_container, flow_id) -> int | None:
    async with db_container() as container:
        return await container.session().scalar(
            sa.select(Flows.flow_run_history_retention_days).where(Flows.id == flow_id)
        )


@pytest.mark.parametrize(
    "body,status,stored",
    [
        ({"policy": {"days": 3}, "expected_effective_days": 7}, 200, 3),
        ({"policy": {"days": 3}, "expected_effective_days": 60}, 409, None),
        ({"policy": {"days": 3}, "expected_effective_days": None}, 409, None),
        ({"policy": None, "expected_effective_days": 60}, 200, None),
        ({"policy": {"days": 30}, "expected_effective_days": 60}, 400, None),
        ({"policy": {"days": 3}, "expected_inherited_days": 7}, 200, 3),
        ({"policy": {"days": 3}, "expected_inherited_days": None}, 409, None),
        ({"policy": {"days": 30}, "expected_inherited_days": None}, 400, None),
    ],
    ids=[
        "the-time-that-applies",
        "another-time",
        "no-time",
        "no-change",
        "over-cap",
        "the-space-time-as-read",
        "another-space-time",
        "over-cap-space-time",
    ],
)
async def test_a_flow_time_names_the_time_that_applied_when_it_was_chosen(
    client,
    admin_token,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
    body,
    status,
    stored,
) -> None:
    """The Space keeps 7 days and the Flow has none, so 7 applies. Mutants: the
    check compares with the Flow's own time; it refuses a request that changes
    nothing; it comes before the Space's cap, which names the limit; the
    Space's time is compared only beside the time that applies."""
    _, flow_id = published_flow_ids
    response = await client.put(
        f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
        json=body,
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == status, response.text
    if status == 409:
        refused = response.json()
        assert (refused["code"], refused["eneo_error_code"], refused["context"]) == (
            "retention_time_changed",
            9087,
            {"current_days": 7},
        )
    if status == 400:
        assert response.json()["code"] == "retention_exceeds_space"
    assert await _flow_days(db_container, flow_id) == stored
    assert await _flow_audits(db_container, flow_id) == (1 if stored else 0)


async def test_a_flow_time_chosen_before_the_space_changed_is_refused(
    client,
    admin_token,
    admin_user,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
) -> None:
    """Another admin raises the Space from 7 to 60 while the dialog that saw 7
    saves 30. Mutant: the PUT compares before the retention lock, or not at
    all, so 30 is saved without the warning a cut from 60 needs."""
    space_id, flow_id = published_flow_ids

    async with db_container(user=admin_user) as raising:
        await raising.space_service().update_space(space_id, data_retention_days=60)
        waiting = asyncio.create_task(
            client.put(
                f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}",
                json={"policy": {"days": 30}, "expected_effective_days": 7},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 4.0
        try:
            while True:
                async with db_container() as probe:
                    if await probe.session().scalar(
                        sa.text("SELECT count(*) FROM pg_locks WHERE NOT granted")
                    ):
                        break
                assert loop.time() < deadline, "the PUT never waited for the lock"
                await asyncio.sleep(0.05)
        except BaseException:
            waiting.cancel()
            raise
    response = await waiting
    assert response.status_code == 409, response.text
    assert response.json()["context"] == {"current_days": 60}
    assert await _flow_days(db_container, flow_id) is None


@pytest.mark.parametrize(
    "body,status,stored",
    [
        (
            {
                "policy": {"days": 30},
                "expected_effective_days": 60,
                "expected_inherited_days": None,
            },
            409,
            60,
        ),
        (
            {
                "policy": {"days": 30},
                "expected_effective_days": 60,
                "expected_inherited_days": 90,
            },
            200,
            30,
        ),
        ({"policy": {"days": 30}, "expected_effective_days": 60}, 200, 30),
        (
            {
                "policy": {"days": 60},
                "expected_effective_days": 60,
                "expected_inherited_days": None,
            },
            200,
            60,
        ),
    ],
    ids=["the-space-had-no-time", "the-space-time-now", "without-it", "no-change"],
)
async def test_a_flow_time_chosen_before_the_space_got_a_time_is_refused(
    client,
    admin_token,
    admin_user,
    published_flow_ids,
    admin_is_space_admin,
    db_container,
    body,
    status,
    stored,
) -> None:
    """The dialog read the Flow's 60 days under a Space without a time: no run
    was removed, so 30 needed no warning. Another admin then gives the Space
    90 days, and 60 still applies. Mutants: only the time that applies is
    compared, so 30 is saved without the warning; the Space's time is compared
    when it was left out, or when the request changes nothing."""
    space_id, flow_id = published_flow_ids
    path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"
    headers = {"Authorization": f"Bearer {admin_token}"}
    async with db_container() as container:
        session = container.session()
        await session.execute(
            sa.update(Flows)
            .where(Flows.id == flow_id)
            .values(flow_run_history_retention_days=60)
        )
        await session.execute(
            sa.update(Spaces)
            .where(Spaces.id == space_id)
            .values(data_retention_days=None)
        )
    read = (await client.get(path, headers=headers)).json()
    assert (read["inherited_policy"], read["effective"]["effective_days"]) == (None, 60)
    async with db_container(user=admin_user) as raising:
        await raising.space_service().update_space(space_id, data_retention_days=90)

    response = await client.put(path, json=body, headers=headers)
    assert response.status_code == status, response.text
    if status == 409:
        refused = response.json()
        assert (refused["code"], refused["eneo_error_code"], refused["context"]) == (
            "retention_time_changed",
            9087,
            {"current_days": 60},
        )
    assert await _flow_days(db_container, flow_id) == stored
    assert await _flow_audits(db_container, flow_id) == (0 if stored == 60 else 1)


@pytest.mark.parametrize("space_days", [60, None], ids=["a-stored-time", "no-time"])
async def test_a_flow_time_in_a_personal_space_saves_with_both_times_as_read(
    client, admin_token, admin_user, db_container, space_days
) -> None:
    """A personal space has no writer for its time, but a time stored outside
    the API still caps its Flows. Mutant: the Space's time is compared with a
    value the policy's answer does not give, so an echo of it is refused."""
    async with db_container() as container:
        session = container.session()
        space_id = await session.scalar(
            sa.select(Spaces.id).where(
                Spaces.tenant_id == admin_user.tenant_id,
                Spaces.user_id == admin_user.id,
            )
        )
        if space_id is None:
            personal = Spaces(
                name=f"Personal retention Space {uuid4()}",
                tenant_id=admin_user.tenant_id,
                user_id=admin_user.id,
            )
            session.add(personal)
            await session.flush()
            space_id = personal.id
        await session.execute(
            sa.update(Spaces)
            .where(Spaces.id == space_id)
            .values(data_retention_days=space_days)
        )
        flow = Flows(
            name=f"Personal retention Flow {uuid4()}",
            tenant_id=admin_user.tenant_id,
            space_id=space_id,
            created_by_user_id=admin_user.id,
            owner_user_id=admin_user.id,
            flow_run_history_retention_days=45,
        )
        session.add(flow)
        await session.flush()
        flow_id = flow.id
    path = f"/api/v1/settings/flow-run-retention-policy/flows/{flow_id}"
    headers = {"Authorization": f"Bearer {admin_token}"}
    read = await client.get(path, headers=headers)
    assert read.status_code == 200, read.text
    policy = read.json()

    response = await client.put(
        path,
        json={
            "policy": {"days": 30},
            "expected_effective_days": policy["effective"]["effective_days"],
            "expected_inherited_days": (policy["inherited_policy"] or {}).get("days"),
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["local_policy"] == {"days": 30}
    assert await _flow_days(db_container, flow_id) == 30
