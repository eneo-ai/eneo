from collections.abc import Sequence
from enum import Enum
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from eneo.embedding_models.domain.chunking import effective_chunk_config
from eneo.files.file_models import FileType
from eneo.info_blobs.info_blob import InfoBlobInDBWithScore
from eneo.main.config import get_settings
from eneo.services.service import DatastoreResult

if TYPE_CHECKING:
    from eneo.collections.domain.collection import Collection
    from eneo.embedding_models.domain.embedding_model import EmbeddingModel
    from eneo.embedding_models.infrastructure.datastore import Datastore
    from eneo.files.file_models import File
    from eneo.info_blobs.info_blob import InfoBlobChunkInDBWithScore, InfoBlobInDB
    from eneo.info_blobs.info_blob_repo import InfoBlobRepository
    from eneo.integration.domain.entities.integration_knowledge import (
        IntegrationKnowledge,
    )
    from eneo.rerank_models.domain.rerank_spec import RerankSpec
    from eneo.sessions.session import SessionInDB
    from eneo.websites.domain.website import Website


class EmbedMethod(str, Enum):
    LAST_QUESTION = "last question"
    CONCATENATE = "concatenate"


def _candidate_count(
    context_window_tokens: Optional[int], embedding_model: "EmbeddingModel"
) -> Optional[int]:
    """How many chunks to fetch so that half the completion context can be filled.

    The other half is left for the prompt, the history and the question. The chunk
    size is the one ingest actually uses for this embedding model, so retrieval and
    ingest agree without anything being stored. The floor keeps a small window from
    producing an empty search.
    """
    if context_window_tokens is None:
        return None
    chunk_size = effective_chunk_config(embedding_model).chunk_size
    return max(1, context_window_tokens // chunk_size // 2)


class ReferencesService:
    def __init__(
        self,
        info_blobs_repo: "InfoBlobRepository",
        datastore: "Datastore",
    ):
        super().__init__()
        self.info_blobs_repo = info_blobs_repo
        self.datastore = datastore

    async def _query_datastore_if_groups_or_websites(
        self,
        question: str,
        collections: list["Collection"],
        websites: list["Website"],
        integration_knowledge_list: Sequence["IntegrationKnowledge"] | None = None,
        context_window_tokens: Optional[int] = None,
        version: int = 1,
        num_chunks_override: int | None = None,
        rerank: Optional["RerankSpec"] = None,
        *,
        session: Optional["SessionInDB"] = None,
        files: list["File"] | None = None,
    ) -> list["InfoBlobChunkInDBWithScore"]:
        integration_knowledge_list = list(integration_knowledge_list or [])
        if collections or websites or integration_knowledge_list:
            embedding_model = None
            if collections:
                embedding_model = collections[0].embedding_model
            elif websites:
                embedding_model = websites[0].embedding_model
            elif integration_knowledge_list:
                embedding_model = integration_knowledge_list[0].embedding_model

            # At least one knowledge source is non-empty, so embedding_model is set.
            assert embedding_model is not None, (
                "embedding_model must be set when knowledge sources are present"
            )
            input_string = self._concatenate_conversation(
                question, session, files, max_input=embedding_model.max_input
            )
            if not input_string:
                return []

            # Named rather than splatted from a dict: a homogeneously typed
            # **kwargs would silently bind to any parameter semantic_search
            # grows later.
            if version == 1:
                autocut_cutoff, chunk_limit = 3, 30
            elif version == 2:
                autocut_cutoff = None
                chunk_limit = _candidate_count(context_window_tokens, embedding_model)
            else:
                raise ValueError(f"Unsupported retrieval version: {version}")
            if num_chunks_override is not None:
                # A caller with its own size, e.g. the widget's fixed retrieval
                # size for visitors, instead of the context-derived default.
                chunk_limit = num_chunks_override

            return await self.datastore.semantic_search(
                input_string,
                embedding_model=embedding_model,
                collections=collections,
                websites=websites,
                integration_knowledge_list=integration_knowledge_list,
                # Deployment-wide relevance floor for injected chunks (off by
                # default; cosine-similarity scales differ per embedding model).
                min_score=get_settings().inject_knowledge_min_score,
                num_chunks=chunk_limit,
                autocut_cutoff=autocut_cutoff,
                rerank=rerank,
            )

        return []

    async def _get_info_blobs_from_chunks(
        self, info_blob_chunks: list["InfoBlobChunkInDBWithScore"]
    ) -> list["InfoBlobInDBWithScore"]:
        if not info_blob_chunks:
            return []

        blob_ids = [chunk.info_blob_id for chunk in info_blob_chunks]
        loaded_blobs = await self.info_blobs_repo.get_by_ids(blob_ids)
        blobs_by_id = {blob.id: blob for blob in loaded_blobs}
        info_blobs: list[InfoBlobInDBWithScore] = []
        for chunk in info_blob_chunks:
            info_blob = blobs_by_id.get(chunk.info_blob_id)
            assert info_blob is not None
            info_blobs.append(
                InfoBlobInDBWithScore(**info_blob.model_dump(), score=chunk.score)
            )

        await self.info_blobs_repo.hydrate_original_availability(info_blobs)
        return info_blobs

    def _get_info_blob_chunks_without_duplicates(
        self, info_blob_chunks: list["InfoBlobChunkInDBWithScore"]
    ) -> list["InfoBlobChunkInDBWithScore"]:
        c: dict[UUID, "InfoBlobChunkInDBWithScore"] = {}

        for chunk in info_blob_chunks:
            if (
                c.get(chunk.info_blob_id) is None
                or c[chunk.info_blob_id].score < chunk.score
            ):
                c[chunk.info_blob_id] = chunk

        return list(c.values())

    def _remove_chunks_without_info_blob(
        self,
        info_blob_chunks: list["InfoBlobChunkInDBWithScore"],
        info_blobs: list["InfoBlobInDB"],
    ):
        info_blob_ids = {blob.id for blob in info_blobs}
        return [
            chunk for chunk in info_blob_chunks if chunk.info_blob_id in info_blob_ids
        ]

    def _concatenate_conversation(
        self,
        question: str,
        session: Optional["SessionInDB"] = None,
        files: list["File"] | None = None,
        *,
        max_input: int | None = None,
    ) -> str:
        """Keep the current question inside the embedding adapter's character slice.

        The adapter keeps the beginning of a query. Reserve the question first,
        then take as many recent whole turns as fit, in conversation order.
        """
        question = question.strip()
        parts = [question] if question else []
        used = len(question)
        if session is not None:
            for turn in reversed(session.questions):
                length = len(turn.question) + 1 + len(turn.answer)
                if parts:
                    length += 1  # newline before the following turn
                if max_input is not None and used + length > max_input:
                    break
                parts.append(f"{turn.question}\n{turn.answer}")
                used += length

        files_text = "\n".join(
            file.text
            for file in files or []
            if file.file_type == FileType.TEXT and file.text is not None
        )
        if files_text:
            separator = 1 if parts else 0
            room = None if max_input is None else max(0, max_input - used - separator)
            parts.append(files_text[:room])
        return "\n".join(reversed(parts)).strip()

    async def get_references(
        self,
        question: str,
        session: Optional["SessionInDB"] = None,
        files: list["File"] | None = None,
        collections: list["Collection"] | None = None,
        websites: list["Website"] | None = None,
        integration_knowledge_list: list["IntegrationKnowledge"] | None = None,
        embed_method: EmbedMethod = EmbedMethod.CONCATENATE,
        context_window_tokens: Optional[int] = None,
        version: int = 1,
        num_chunks_override: int | None = None,
        rerank: Optional["RerankSpec"] = None,
    ) -> "DatastoreResult":
        collections = collections or []
        websites = websites or []
        integration_knowledge_list = integration_knowledge_list or []

        include_context = embed_method == EmbedMethod.CONCATENATE
        chunks = await self._query_datastore_if_groups_or_websites(
            question,
            session=session if include_context else None,
            files=files if include_context else None,
            collections=collections,
            websites=websites,
            integration_knowledge_list=integration_knowledge_list,
            context_window_tokens=context_window_tokens,
            version=version,
            num_chunks_override=num_chunks_override,
            rerank=rerank,
        )
        no_duplicate_chunks = self._get_info_blob_chunks_without_duplicates(chunks)
        info_blobs = await self._get_info_blobs_from_chunks(no_duplicate_chunks)

        return DatastoreResult(
            chunks=chunks,
            no_duplicate_chunks=no_duplicate_chunks,
            info_blobs=info_blobs,
        )
