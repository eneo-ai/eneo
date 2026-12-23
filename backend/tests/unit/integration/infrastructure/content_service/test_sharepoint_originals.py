"""Storing a synced table's bytes: admission, quota and the attached original."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from eneo.integration.infrastructure.content_service.sharepoint_originals import (
    AttachedOriginal,
    SharePointOriginals,
    attached_original_state,
)
from eneo.integration.infrastructure.content_service.sharepoint_results import (
    build_summary_stats,
    initialize_stats,
)
from eneo.integration.infrastructure.content_service.utils import DownloadedOriginal
from eneo.main.exceptions import TenantQuotaExceededException
from eneo.object_content.content import ObjectContentUnavailableError

SHA_A = b"\x01" * 32
SHA_B = b"\x02" * 32


def _prepared(sha=SHA_A, size=5):
    return SimpleNamespace(captured=SimpleNamespace(sha256=sha, size_bytes=size))


def _attached(sha=SHA_A, size=5, usable=True):
    return SimpleNamespace(sha256=sha, size_bytes=size, usable=usable)


def _causes(stats):
    return [detail["params"]["cause"] for detail in stats["skipped_details"]]


@pytest.fixture
def originals():
    service = SharePointOriginals(AsyncMock(), MagicMock())
    service._upload_admission = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            knowledge_file_maximum_bytes=10,
            new_write_storage_target="postgres_inline",
            object_store_revision=None,
            policy_revision=1,
        )
    )
    return service


class TestAttachedOriginalState:
    def test_nothing_to_compare_without_bytes(self):
        assert attached_original_state(None, None, None) is AttachedOriginal.CURRENT
        assert (
            attached_original_state(_attached(), None, None) is AttachedOriginal.CURRENT
        )

    @pytest.mark.parametrize(
        ("attached", "expected"),
        [
            (_attached(SHA_A), AttachedOriginal.CURRENT),
            (_attached(SHA_B), AttachedOriginal.REPLACE),
            (_attached(SHA_A, usable=False), AttachedOriginal.REPLACE),
            (None, AttachedOriginal.REPLACE),
        ],
    )
    def test_retained_bytes(self, attached, expected):
        assert attached_original_state(attached, _prepared(SHA_A), SHA_A) is expected

    @pytest.mark.parametrize(
        ("attached", "expected"),
        [
            (_attached(SHA_A), AttachedOriginal.CURRENT),
            (_attached(SHA_B), AttachedOriginal.STALE),
            (_attached(SHA_B, usable=False), AttachedOriginal.CURRENT),
            (None, AttachedOriginal.CURRENT),
        ],
    )
    def test_dropped_bytes_are_stale_only_when_they_differ(self, attached, expected):
        assert attached_original_state(attached, None, SHA_A) is expected


class TestQuota:
    @pytest.mark.parametrize(
        ("replaces", "charged"),
        [
            (None, 50_000),
            (_attached(SHA_B, size=40_000), 10_000),
            (_attached(SHA_B, size=80_000), 0),
            (_attached(SHA_A, size=50_000), 0),
        ],
        ids=["new", "grows", "shrinks", "unchanged"],
    )
    async def test_only_the_growth_is_charged(self, originals, replaces, charged):
        stats = initialize_stats()

        assert await originals.fits_quota(
            _prepared(SHA_A, size=50_000),
            text="rows",
            filename="sales.xlsx",
            stats=stats,
            replaces=replaces,
        )

        ensure = originals.info_blob_service.quota_service.ensure_capacity
        ensure.assert_awaited_once_with(charged + len(b"rows"))
        assert stats["skipped_details"] == []

    async def test_a_full_quota_is_a_note_not_a_skipped_file(self, originals):
        quota = originals.info_blob_service.quota_service
        quota.ensure_capacity.side_effect = TenantQuotaExceededException("full")
        stats = initialize_stats()

        assert not await originals.fits_quota(
            _prepared(), text="rows", filename="sales.xlsx", stats=stats
        )

        (note,) = stats["skipped_details"]
        assert note["file"] == "sales.xlsx"
        assert note["reason"] == "Original not kept: quota"
        assert _causes(stats) == ["quota"] and stats["skipped_items"] == 0


class TestPrepared:
    async def test_a_file_over_the_limit_is_not_kept(self, originals):
        stats = initialize_stats()
        download = DownloadedOriginal(b"x" * 11, "text/csv", "big.csv")

        async with originals.prepared(download, stats=stats) as original:
            assert original is None

        assert _causes(stats) == ["file_size"]

    async def test_storage_trouble_yields_no_original(self, originals):
        originals.object_content.ensure_target_ready = AsyncMock(
            side_effect=ObjectContentUnavailableError("store down")
        )
        stats = initialize_stats()
        download = DownloadedOriginal(b"x", "text/csv", "ok.csv")

        async with originals.prepared(download, stats=stats) as original:
            assert original is None

        assert _causes(stats) == ["storage"]

    async def test_without_a_content_store_nothing_is_captured_or_noted(self):
        stats = initialize_stats()
        download = DownloadedOriginal(b"x", "text/csv", "ok.csv")

        async with SharePointOriginals(AsyncMock(), None).prepared(
            download, stats=stats
        ) as original:
            assert original is None

        assert stats["skipped_details"] == []


def test_notes_never_push_a_skipped_file_off_the_capped_list(originals):
    stats = initialize_stats()
    for index in range(60):
        originals._note_not_kept(stats, f"{index}.xlsx", "quota")
    stats["skipped_details"].append({"file": "scan.pdf", "reason": "Empty"})

    summary = build_summary_stats(stats)

    assert summary["skipped_details"][0]["file"] == "scan.pdf"
