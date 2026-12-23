"""Publishing one downloaded table: its original, the indexed text and fallbacks."""

import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.files.tabular_index import LARGE_TABLE_MARKER, SAMPLE_NOTICE
from eneo.integration.domain.skip_reasons import (
    CORRUPT_FILE_REASON,
    extraction_limit_reason,
)
from eneo.integration.infrastructure.content_service.sharepoint_index import (
    SharePointIndex,
)
from eneo.integration.infrastructure.content_service.sharepoint_results import (
    initialize_stats,
)
from eneo.integration.infrastructure.content_service.utils import (
    DownloadedOriginal,
    ExtractionResult,
    error_reason,
)

URL = "https://sharepoint.invalid/x"
CSV = b"id,name\n1,Ada\n2,Bo"
CSV_TEXT = CSV.decode()
CSV_SHA = hashlib.sha256(CSV).digest()
OTHER_SHA = b"\x02" * 32
SAMPLE = f"File: people.csv\n\n{LARGE_TABLE_MARKER}2 rows. {SAMPLE_NOTICE}\n\nid, name"
TOO_HEAVY = extraction_limit_reason("document resource limit")


@pytest.fixture
def knowledge():
    return SimpleNamespace(id=uuid4(), size=500, embedding_model=MagicMock())


@pytest.fixture
def info_blobs():
    service = AsyncMock()
    repo = service.repo
    repo.session = None
    repo.get_by_sharepoint_item_and_integration_knowledge.return_value = None
    repo.get_original.return_value = None
    service.publish_info_blob_without_validation.return_value = SimpleNamespace(
        size=100
    )
    service.release_original_without_validation.return_value = SimpleNamespace(size=60)
    return service


class _Originals:
    """Keeps every original, or none when ``original`` is None or quota is full."""

    def __init__(self, original, fits=True):
        self.original, self.fits, self.checked = original, fits, []

    @asynccontextmanager
    async def prepared(self, download, *, stats):
        yield self.original

    async def fits_quota(self, original, **kwargs):
        self.checked.append(kwargs)
        return self.fits


def _original(sha=CSV_SHA):
    return SimpleNamespace(captured=SimpleNamespace(sha256=sha, size_bytes=len(CSV)))


def _attached(sha, usable=True):
    return SimpleNamespace(sha256=sha, size_bytes=5, usable=usable)


def _index(info_blobs, originals):
    knowledge_repo = AsyncMock()
    knowledge_repo.adjust_size.side_effect = lambda _id, delta: 500 + delta
    user = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    return SharePointIndex(info_blobs, knowledge_repo, user, None, originals)


def _table(text=CSV_TEXT, skip_reason=None):
    return ExtractionResult(
        text=text,
        skip_reason=skip_reason,
        content_type="text/csv",
        original=DownloadedOriginal(CSV, "text/csv", "people.csv"),
    )


def _indexed(info_blobs, text, attached):
    """The document as an earlier sync left it: ``text``, with ``attached``."""
    repo = info_blobs.repo
    existing = SimpleNamespace(
        id=uuid4(),
        title="people.csv",
        url=URL,
        size=100,
        source_metadata=None,
        content_hash=SharePointIndex._content_hash(text, [], title="people.csv"),
    )
    repo.get_by_sharepoint_item_and_integration_knowledge.return_value = existing
    repo.get_original.return_value = attached
    return existing


async def _publish(index, knowledge, extraction):
    return await index._publish_extraction(
        extraction,
        title="people.csv",
        url=URL,
        integration_knowledge=knowledge,
        sharepoint_item_id="item-1",
        source_metadata=None,
        stats=initialize_stats(),
    )


def _published(info_blobs):
    publish = info_blobs.publish_info_blob_without_validation
    publish.assert_awaited_once()
    return publish.await_args.args[0].text, publish.await_args.kwargs["original"]


async def test_a_table_is_indexed_with_its_original(info_blobs, knowledge):
    original = _original()
    index = _index(info_blobs, _Originals(original))

    assert await _publish(index, knowledge, _table()) == ("added", None)

    assert _published(info_blobs) == (CSV_TEXT, original)


async def test_a_file_without_bytes_never_asks_about_originals(info_blobs, knowledge):
    _indexed(info_blobs, "Slides", None)
    index = _index(info_blobs, _Originals(None))

    outcome = await _publish(index, knowledge, ExtractionResult.ok("Slides"))

    assert outcome == ("unchanged", None)
    info_blobs.repo.get_original.assert_not_awaited()
    info_blobs.publish_info_blob_without_validation.assert_not_awaited()


class TestLargeTable:
    """The sample points to the table tools, so it needs the original behind it."""

    async def test_the_sample_is_indexed_while_the_original_is_kept(
        self, info_blobs, knowledge
    ):
        original = _original()
        originals = _Originals(original)

        await _publish(_index(info_blobs, originals), knowledge, _table(SAMPLE))

        assert _published(info_blobs) == (SAMPLE, original)
        assert originals.checked[0]["text"] == SAMPLE

    @pytest.mark.parametrize(
        "originals",
        [_Originals(None), _Originals(_original(), fits=False)],
        ids=["not-captured", "over-quota"],
    )
    async def test_every_row_is_indexed_without_it(
        self, info_blobs, knowledge, originals
    ):
        await _publish(_index(info_blobs, originals), knowledge, _table(SAMPLE))

        assert _published(info_blobs) == (CSV_TEXT, None)


class TestTooHeavyToExtract:
    async def test_it_is_indexed_by_name_with_its_original(self, info_blobs, knowledge):
        original = _original()
        index = _index(info_blobs, _Originals(original))

        outcome = await _publish(index, knowledge, _table(None, TOO_HEAVY))

        assert outcome == ("added", None)
        text, kept = _published(info_blobs)
        assert text.startswith("Spreadsheet: people.csv") and kept is original

    async def test_without_an_original_it_is_skipped(self, info_blobs, knowledge):
        index = _index(info_blobs, _Originals(None))

        outcome = await _publish(index, knowledge, _table(None, TOO_HEAVY))

        assert outcome == (None, TOO_HEAVY)
        info_blobs.publish_info_blob_without_validation.assert_not_awaited()

    async def test_a_copy_of_the_same_bytes_is_left_as_it_is(
        self, info_blobs, knowledge
    ):
        _indexed(info_blobs, CSV_TEXT, _attached(CSV_SHA))
        index = _index(info_blobs, _Originals(_original()))

        outcome = await _publish(index, knowledge, _table(None, TOO_HEAVY))

        assert outcome == ("unchanged", None)
        info_blobs.publish_info_blob_without_validation.assert_not_awaited()


async def test_a_file_the_parser_calls_corrupt_is_never_a_stub(info_blobs, knowledge):
    index = _index(info_blobs, _Originals(_original()))
    reason = error_reason(CORRUPT_FILE_REASON)

    assert await _publish(index, knowledge, _table(None, reason)) == (None, reason)

    info_blobs.publish_info_blob_without_validation.assert_not_awaited()


class TestUnchangedText:
    """The bytes can change behind text that stays the same."""

    async def test_the_same_bytes_change_nothing(self, info_blobs, knowledge):
        _indexed(info_blobs, SAMPLE, _attached(CSV_SHA))
        index = _index(info_blobs, _Originals(_original()))

        outcome = await _publish(index, knowledge, _table(SAMPLE))

        assert outcome == ("unchanged", None)
        info_blobs.publish_info_blob_without_validation.assert_not_awaited()
        info_blobs.release_original_without_validation.assert_not_awaited()

    @pytest.mark.parametrize(
        ("attached", "outcome"),
        [(_attached(OTHER_SHA), "updated"), (None, "unchanged")],
        ids=["changed-bytes", "first-original"],
    )
    async def test_a_new_original_is_attached(
        self, info_blobs, knowledge, attached, outcome
    ):
        _indexed(info_blobs, SAMPLE, attached)
        original = _original()
        index = _index(info_blobs, _Originals(original))

        assert await _publish(index, knowledge, _table(SAMPLE)) == (outcome, None)

        assert _published(info_blobs) == (SAMPLE, original)
        publish = info_blobs.publish_info_blob_without_validation
        assert publish.await_args.kwargs["attach_original_in_place"] is True

    async def test_a_stale_original_is_released(self, info_blobs, knowledge):
        existing = _indexed(info_blobs, CSV_TEXT, _attached(OTHER_SHA))
        index = _index(info_blobs, _Originals(None))

        assert await _publish(index, knowledge, _table()) == ("updated", None)

        info_blobs.release_original_without_validation.assert_awaited_once_with(
            existing.id
        )
        info_blobs.publish_info_blob_without_validation.assert_not_awaited()
        assert knowledge.size == 460

    async def test_a_dropped_original_behind_a_sample_republishes_every_row(
        self, info_blobs, knowledge
    ):
        _indexed(info_blobs, SAMPLE, _attached(OTHER_SHA))
        index = _index(info_blobs, _Originals(None))

        assert await _publish(index, knowledge, _table(SAMPLE)) == ("updated", None)

        assert _published(info_blobs) == (CSV_TEXT, None)
        info_blobs.release_original_without_validation.assert_not_awaited()
