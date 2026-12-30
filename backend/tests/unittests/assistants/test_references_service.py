from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from eneo.assistants.references import EmbedMethod, ReferencesService
from eneo.files.file_models import FileType
from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore, InfoBlobInDB
from tests.fixtures import TEST_UUID


def _create_chunk_with_score(score: float, info_blob_id: str = TEST_UUID):
    return InfoBlobChunkInDBWithScore(
        info_blob_id=info_blob_id,
        score=score,
        user_id=1,
        id=TEST_UUID,
        chunk_no=1,
        text="chunk",
        group_id=1,
        embedding=[1, 2, 3],
        tenant_id=TEST_UUID,
        info_blob_title="title",
    )


def test_remove_duplicate_chunk_keep_highest_score_one_info_blob():
    service = ReferencesService(AsyncMock(), AsyncMock())

    chunks = [
        _create_chunk_with_score(0.9),
        _create_chunk_with_score(0.3),
        _create_chunk_with_score(0.1),
    ]

    pruned_chunks = service._get_info_blob_chunks_without_duplicates(chunks)

    assert pruned_chunks == [_create_chunk_with_score(0.9)]


def test_remove_duplicate_chunks_multiple_info_blobs():
    service = ReferencesService(AsyncMock(), AsyncMock())

    blob_2_id = uuid4()
    blob_3_id = uuid4()

    chunks = [
        _create_chunk_with_score(0.9),
        _create_chunk_with_score(0.7, blob_2_id),
        _create_chunk_with_score(0.3),
        _create_chunk_with_score(0.25, blob_2_id),
        _create_chunk_with_score(0.1),
        _create_chunk_with_score(0.001, blob_3_id),
    ]

    pruned_chunks = service._get_info_blob_chunks_without_duplicates(chunks)

    assert pruned_chunks == [
        _create_chunk_with_score(0.9),
        _create_chunk_with_score(0.7, blob_2_id),
        _create_chunk_with_score(0.001, blob_3_id),
    ]


@pytest.mark.parametrize(
    ("num_questions", "expected_answer"),
    (
        (1, "Question 0\nAnswer 0\nnext question"),
        (2, "Question 0\nAnswer 0\nQuestion 1\nAnswer 1\nnext question"),
        (0, "next question"),
    ),
)
def test_concatenate_session_and_question(num_questions: int, expected_answer: str):
    def get_questions(num_questions: int):
        questions = []
        for i in range(num_questions):
            question = MagicMock()
            question.question = f"Question {i}"
            question.answer = f"Answer {i}"
            questions.append(question)

        return questions

    questions = get_questions(num_questions)
    session = MagicMock()
    session.questions = questions

    service = ReferencesService(AsyncMock(), AsyncMock())
    concatenated_session = service._concatenate_conversation("next question", session)
    assert concatenated_session == expected_answer


def test_concatenate_session_is_null():
    service = ReferencesService(AsyncMock(), AsyncMock())
    concatenated_session = service._concatenate_conversation("next question", None)
    assert concatenated_session == "next question"


def _service_with_datastore():
    datastore = MagicMock()
    datastore.semantic_search = AsyncMock(return_value=[])
    return ReferencesService(AsyncMock(), datastore), datastore


def _embedding_model(max_input: int | None = 8191) -> MagicMock:
    embedding_model = MagicMock(max_input=max_input)
    embedding_model.name = "model"
    return embedding_model


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        (None, "older question\nanswer\nnew\nreply\nnow"),
        (len("new\nreply\nnow"), "new\nreply\nnow"),
        (len("new\nreply\nnow") - 1, "new\nrepl\nnow"),
        (len("now"), "now"),
    ],
)
async def test_search_keeps_the_question_and_recent_context(limit, expected):
    service, datastore = _service_with_datastore()
    session = MagicMock(
        questions=[
            MagicMock(question="older question", answer="answer"),
            MagicMock(question="new", answer="reply"),
        ]
    )
    await service.get_references(
        question="now",
        session=session,
        websites=[MagicMock(embedding_model=_embedding_model(limit))],
    )
    assert datastore.semantic_search.await_args.args[0] == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [("now", "ab\nnow"), ("", "abcdef"), ("longer question", "longer question")],
)
async def test_attachment_uses_only_the_space_left_by_the_question(question, expected):
    service, datastore = _service_with_datastore()
    await service.get_references(
        question=question,
        files=[MagicMock(file_type=FileType.TEXT, text="abcdefg")],
        integration_knowledge_list=[MagicMock(embedding_model=_embedding_model(6))],
    )
    assert datastore.semantic_search.await_args.args[0] == expected


@pytest.mark.parametrize("refused_paste", [False, True])
async def test_a_short_follow_up_keeps_its_topic_across_a_long_answer_or_refusal(
    refused_paste,
):
    service, datastore = _service_with_datastore()
    turns = [MagicMock(question="Hur söker jag bygglov?", answer="Ansökan " * 100)]
    if refused_paste:
        turns.append(MagicMock(question="protokoll " * 500, answer=""))
    await service.get_references(
        question="Vad kostar det?",
        session=MagicMock(questions=turns),
        collections=[MagicMock(embedding_model=_embedding_model(512))],
    )
    query = datastore.semantic_search.await_args.args[0]
    assert len(query) <= 512
    assert query.startswith("Hur söker jag bygglov?\nAnsökan ")
    assert query.endswith("Vad kostar det?")
    assert "protokoll" not in query


async def test_the_topic_survives_two_short_follow_ups_to_long_answers():
    service, datastore = _service_with_datastore()
    turns = [
        MagicMock(question="Hur söker jag bygglov?", answer="Ansökan " * 100),
        MagicMock(question="Vad kostar det?", answer="Avgiften " * 100),
    ]
    await service.get_references(
        question="Hur lång tid tar det?",
        session=MagicMock(questions=turns),
        collections=[MagicMock(embedding_model=_embedding_model(512))],
    )
    query = datastore.semantic_search.await_args.args[0]
    assert len(query) <= 512
    assert query.startswith("Hur söker jag bygglov?")
    assert "Vad kostar det?\nAvgiften " in query
    assert query.endswith("Hur lång tid tar det?")


async def test_search_reserves_the_current_attachment_before_history():
    service, datastore = _service_with_datastore()
    await service.get_references(
        question="Vad gäller?",
        session=MagicMock(questions=[MagicMock(question="Möte", answer="I maj")]),
        files=[MagicMock(file_type=FileType.TEXT, text="Ansökan om bygglov")],
        collections=[MagicMock(embedding_model=_embedding_model(30))],
    )
    assert (
        datastore.semantic_search.await_args.args[0]
        == "Ansökan om bygglov\nVad gäller?"
    )


async def test_last_question_search_still_ignores_history_that_fits():
    service, datastore = _service_with_datastore()
    await service.get_references(
        question="now",
        session=MagicMock(questions=[MagicMock(question="old", answer="reply")]),
        collections=[MagicMock(embedding_model=_embedding_model())],
        embed_method=EmbedMethod.LAST_QUESTION,
    )
    assert datastore.semantic_search.await_args.args[0] == "now"


def _patch_min_score(monkeypatch, min_score):
    monkeypatch.setattr(
        "eneo.assistants.references.get_settings",
        lambda: MagicMock(inject_knowledge_min_score=min_score),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("version", (1, 2))
async def test_inject_retrieval_applies_configured_relevance_floor(
    monkeypatch, version
):
    _patch_min_score(monkeypatch, 0.3)
    service, datastore = _service_with_datastore()

    await service._query_datastore_if_groups_or_websites(
        "question",
        collections=[MagicMock(embedding_model=_embedding_model())],
        websites=[],
        context_window_tokens=10_000,
        version=version,
    )

    assert datastore.semantic_search.await_args.kwargs["min_score"] == 0.3


@pytest.mark.asyncio
async def test_relevance_floor_is_off_when_unset(monkeypatch):
    _patch_min_score(monkeypatch, None)
    service, datastore = _service_with_datastore()

    await service._query_datastore_if_groups_or_websites(
        "question",
        collections=[MagicMock(embedding_model=_embedding_model())],
        websites=[],
        context_window_tokens=10_000,
        version=2,
    )

    assert datastore.semantic_search.await_args.kwargs["min_score"] is None


@pytest.mark.asyncio
async def test_info_blob_references_hydrate_original_availability_once():
    blob_ids = [uuid4(), uuid4()]
    repository = AsyncMock()
    repository.get_by_ids.return_value = [
        InfoBlobInDB(
            id=blob_ids[0],
            embedding_model_id=uuid4(),
            user_id=uuid4(),
            tenant_id=uuid4(),
            size=10,
            source_id=uuid4(),
            version_state="active",
            text="available",
        ),
        InfoBlobInDB(
            id=blob_ids[1],
            embedding_model_id=uuid4(),
            user_id=uuid4(),
            tenant_id=uuid4(),
            size=12,
            source_id=uuid4(),
            version_state="active",
            text="unavailable",
        ),
    ]

    async def hydrate(blobs):
        blobs[0].original_available = True
        blobs[1].original_available = False

    repository.hydrate_original_availability.side_effect = hydrate
    service = ReferencesService(repository, AsyncMock())

    result = await service._get_info_blobs_from_chunks(
        [
            _create_chunk_with_score(0.9, blob_ids[0]),
            _create_chunk_with_score(0.8, blob_ids[1]),
        ]
    )

    repository.get_by_ids.assert_awaited_once_with(blob_ids)
    repository.get.assert_not_called()
    repository.hydrate_original_availability.assert_awaited_once_with(result)
    assert [blob.original_available for blob in result] == [True, False]


@pytest.mark.asyncio
async def test_info_blob_references_skip_repository_for_empty_chunks():
    repository = AsyncMock()
    service = ReferencesService(repository, AsyncMock())

    assert await service._get_info_blobs_from_chunks([]) == []

    repository.get_by_ids.assert_not_awaited()
    repository.hydrate_original_availability.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("context_window_tokens", "max_input", "expected_limit"),
    [
        (100_000, 8191, 250),  # 200-token chunks: today's count
        (100_000, 100, 500),  # the model clamps chunks to 100, so twice as many fit
        (100, 8191, 1),  # a window below one chunk still searches
    ],
)
async def test_version_2_fetches_enough_chunks_to_fill_half_the_context(
    monkeypatch, context_window_tokens, max_input, expected_limit
):
    from eneo.embedding_models.domain import chunking

    monkeypatch.setattr(chunking.settings, "chunk_size", 200)
    monkeypatch.setattr(chunking.settings, "chunk_overlap", 40)
    _patch_min_score(monkeypatch, None)
    service, datastore = _service_with_datastore()
    await service._query_datastore_if_groups_or_websites(
        "question",
        collections=[MagicMock(embedding_model=_embedding_model(max_input))],
        websites=[],
        context_window_tokens=context_window_tokens,
        version=2,
    )

    assert datastore.semantic_search.await_args.kwargs["num_chunks"] == expected_limit


@pytest.mark.asyncio
async def test_version_1_keeps_its_fixed_candidate_count(monkeypatch):
    _patch_min_score(monkeypatch, None)
    service, datastore = _service_with_datastore()

    await service._query_datastore_if_groups_or_websites(
        "question",
        collections=[MagicMock(embedding_model=_embedding_model())],
        websites=[],
        context_window_tokens=100_000,
        version=1,
    )

    kwargs = datastore.semantic_search.await_args.kwargs
    assert (kwargs["num_chunks"], kwargs["autocut_cutoff"]) == (30, 3)


@pytest.mark.parametrize("num_chunks", [None, 8])
async def test_get_references_hands_the_rerank_spec_to_the_datastore(num_chunks):
    datastore = AsyncMock()
    datastore.semantic_search = AsyncMock(return_value=[])
    service = ReferencesService(AsyncMock(), datastore)
    spec = object()
    collection = MagicMock()

    await service.get_references(
        question="q",
        collections=[collection],
        version=2,
        rerank=spec,
        num_chunks_override=num_chunks,
    )

    assert datastore.semantic_search.await_args.kwargs["rerank"] is spec
    assert datastore.semantic_search.await_args.kwargs["num_chunks"] == num_chunks


async def test_get_references_passes_no_spec_by_default():
    datastore = AsyncMock()
    datastore.semantic_search = AsyncMock(return_value=[])
    service = ReferencesService(AsyncMock(), datastore)

    await service.get_references(question="q", collections=[MagicMock()])

    assert datastore.semantic_search.await_args.kwargs["rerank"] is None
