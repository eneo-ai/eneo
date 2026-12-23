"""Audit downloads grant one short-lived export capability, never a session."""

import time
from uuid import uuid4

import pytest

from eneo.authentication import signed_urls
from eneo.files.file_models import ContentDisposition

SESSION = "5a3f0f0e-6f43-4a8e-9a57-3f1c2b7d9e10"


def test_export_token_is_bound_to_tenant_job_and_audience():
    job_id, tenant_id, actor_id = uuid4(), uuid4(), uuid4()
    now = int(time.time())
    token = signed_urls.generate_audit_export_download_token(
        job_id,
        now + 60,
        tenant_id,
        access_session_id=SESSION,
        actor_id=actor_id,
        issued_at=now,
    )
    payload = signed_urls.verify_audit_export_download_token(token)
    assert payload is not None
    assert payload["job_id"] == str(job_id)
    assert payload["tenant_id"] == str(tenant_id)
    assert payload["access_session_id"] == SESSION
    assert payload["actor_id"] == str(actor_id)
    assert payload["expires_at"] - payload["issued_at"] == 60
    assert signed_urls.verify_file_original_download_token(token) is None
    file_token = signed_urls.generate_file_original_download_token(
        job_id, now + 60, ContentDisposition.ATTACHMENT, tenant_id
    )
    assert signed_urls.verify_audit_export_download_token(file_token) is None


def test_export_token_rejects_expiry_tamper_and_excess_lifetime():
    job_id, tenant_id = uuid4(), uuid4()
    now = int(time.time())
    expired = signed_urls.generate_audit_export_download_token(
        job_id,
        now - 1,
        tenant_id,
        access_session_id=SESSION,
        actor_id=None,
        issued_at=now - 61,
    )
    assert signed_urls.verify_audit_export_download_token(expired) is None
    token = signed_urls.generate_audit_export_download_token(
        job_id, now + 60, tenant_id, access_session_id=SESSION, actor_id=None
    )
    message, signature = token.split(".")
    assert (
        signed_urls.verify_audit_export_download_token(message[:-2] + "xx." + signature)
        is None
    )
    with pytest.raises(ValueError, match="may not live longer"):
        signed_urls.generate_audit_export_download_token(
            job_id,
            now + 61,
            tenant_id,
            access_session_id=SESSION,
            actor_id=None,
            issued_at=now,
        )


def test_export_token_of_a_caller_without_a_user_row_names_no_actor():
    token = signed_urls.generate_audit_export_download_token(
        uuid4(),
        int(time.time()) + 60,
        uuid4(),
        access_session_id=SESSION,
        actor_id=None,
    )

    payload = signed_urls.verify_audit_export_download_token(token)

    assert payload is not None
    assert "actor_id" not in payload


@pytest.mark.parametrize(
    "purpose_claims",
    [
        {},
        {"access_session_id": ""},
        {"access_session_id": SESSION, "actor_id": "not-a-user-id"},
    ],
)
def test_export_token_without_a_session_or_with_a_malformed_actor_is_refused(
    purpose_claims,
):
    """A token signed with the export key is still refused unless it names the
    access session it was issued under."""
    now = int(time.time())
    token = signed_urls._generate_token(
        uuid4(),
        now + 60,
        ContentDisposition.ATTACHMENT,
        signing_key=signed_urls._AUDIT_EXPORT_DOWNLOAD_KEY,
        audience=signed_urls.AUDIT_EXPORT_DOWNLOAD_AUDIENCE,
        tenant_id=uuid4(),
        resource_claim="job_id",
        maximum_lifetime_seconds=60,
        issued_at=now,
        purpose_claims=purpose_claims,
    )

    assert signed_urls.verify_audit_export_download_token(token) is None


def test_purpose_claims_cannot_replace_a_claim_of_the_contract():
    tenant_id = uuid4()
    now = int(time.time())
    token = signed_urls._generate_token(
        uuid4(),
        now + 60,
        ContentDisposition.ATTACHMENT,
        signing_key=signed_urls._AUDIT_EXPORT_DOWNLOAD_KEY,
        audience=signed_urls.AUDIT_EXPORT_DOWNLOAD_AUDIENCE,
        tenant_id=tenant_id,
        resource_claim="job_id",
        maximum_lifetime_seconds=60,
        issued_at=now,
        purpose_claims={"access_session_id": SESSION, "tenant_id": str(uuid4())},
    )

    payload = signed_urls.verify_audit_export_download_token(token)

    assert payload is not None
    assert payload["tenant_id"] == str(tenant_id)
