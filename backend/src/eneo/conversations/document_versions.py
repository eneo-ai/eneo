"""A reader's edit of a conversation document, saved as its next version.

The assistant writes documents as Markdown and the reader edits them in Eneo.
An edit is kept in the editor until the reader saves; a save makes a File
that points, through ``revises_file_id``, at the version it was made from.
There is no merging: a version is a whole document, like the ones the
assistant's document tools make. Restoring an older version is a save of its
text.

A Markdown document is saved when the reader asks, and every save is one more
version. A presentation is saved by itself each time the reader pauses, as a
whole file with its images, so there the versions follow the reader's editing
sessions instead: a save takes the place of the one before it for as long as
the reader keeps editing. Only the reader's own save is ever replaced, never a
version the assistant made or one that a question has been asked about.

The new version joins the same turn as the version it revises, as one of that
turn's generated files. Everything that reads a conversation's documents (the
viewer, export, the model's history) then sees it without knowing how it came
to be, and the model is told which version is current when its earlier tool
result is replayed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from eneo.conversations.document_export import conversation_document_turn
from eneo.files.file_models import FileInUseError
from eneo.main.exceptions import NotFoundException
from eneo.mcp_servers.domain.entities.mcp_server import MARKDOWN_MIME_TYPE

if TYPE_CHECKING:
    from eneo.files.file_models import File
    from eneo.files.file_service import FileService
    from eneo.questions.questions_repo import QuestionRepository
    from eneo.sessions.session import SessionInDB

_NOT_FOUND = "Document not found in this conversation"
# A pause longer than this between two saves ends an editing session.
_EDITING_PAUSE = timedelta(minutes=30)


@dataclass(frozen=True)
class SavedDocumentVersion:
    """The version the reader now has: new when ``created``, else the one saved from."""

    file: "File"
    created: bool
    question_id: UUID


async def _replaceable(
    deck: "File",
    *,
    question_id: UUID,
    session_id: UUID,
    user_id: UUID,
    question_repo: "QuestionRepository",
) -> bool:
    """Whether ``deck`` is what this reader saved a moment ago, unasked about."""
    saved_at = deck.created_at
    return (
        deck.revises_file_id is not None
        and deck.user_id == user_id
        and saved_at is not None
        and datetime.now(timezone.utc) - saved_at <= _EDITING_PAUSE
        and await question_repo.is_readers_save(
            question_id=question_id, file_id=deck.id
        )
        and not await question_repo.asked_after(session_id=session_id, moment=saved_at)
    )


async def _take_place_of(
    deck: "File",
    revision: "File",
    *,
    question_id: UUID,
    file_service: "FileService",
    question_repo: "QuestionRepository",
) -> "File":
    """Put ``revision`` where ``deck`` was, and delete ``deck``.

    A version that something else uses stays, with the revision after it. All
    of it is undone then: a version left without its successor could be edited
    once more in another window, and one of the two edits would be lost.
    """
    try:
        async with question_repo.session.begin_nested():
            moved = await file_service.link_version(
                revision, revises_file_id=deck.revises_file_id
            )
            await question_repo.remove_generated_file(
                question_id=question_id, file_id=deck.id
            )
            await file_service.delete_file(deck.id)
    except FileInUseError:
        return revision
    return moved


async def save_document_version(
    *,
    conversation: "SessionInDB",
    file_id: UUID,
    content: str,
    # The saving reader, whose own latest save of a presentation is replaced.
    user_id: UUID,
    file_service: "FileService",
    question_repo: "QuestionRepository",
) -> SavedDocumentVersion:
    """Save a Markdown or PowerPoint revision in the authorised conversation.

    ``file_id`` is the version the reader edited; it must be a generated
    document one of the conversation's turns holds. Saving the same text the
    version already has makes nothing and hands that version back.
    """
    from eneo.conversations.presentation_versions import render_edit
    from eneo.mcp_servers.domain.entities.mcp_server import PPTX_MIME_TYPE

    for turn in conversation.questions or []:
        for deck in turn.generated_files or []:
            if deck.id != file_id or deck.mimetype != PPTX_MIME_TYPE:
                continue
            original = await file_service.presentation_original(deck.id)
            rendered = await render_edit(original, content)
            if rendered is None:
                return SavedDocumentVersion(
                    file=deck, created=False, question_id=turn.id
                )
            # The slides are rendered. From here a question waits for the save,
            # or the save sees it: the version a question is about has to stay.
            await question_repo.lock_conversation(conversation.id)
            revision = await file_service.save_generated_document(
                rendered,
                name=deck.name,
                mimetype=PPTX_MIME_TYPE,
                revises_file_id=deck.id,
            )
            await question_repo.add_generated_file(question_id=turn.id, file=revision)
            if await _replaceable(
                deck,
                question_id=turn.id,
                session_id=conversation.id,
                user_id=user_id,
                question_repo=question_repo,
            ):
                revision = await _take_place_of(
                    deck,
                    revision,
                    question_id=turn.id,
                    file_service=file_service,
                    question_repo=question_repo,
                )
            return SavedDocumentVersion(
                file=revision, created=True, question_id=turn.id
            )
    found = conversation_document_turn(conversation, file_id)
    if found is None:
        raise NotFoundException(_NOT_FOUND)
    question, base = found
    # The stored text of a document drops the file's final newline.
    if base.text is not None and base.text.rstrip("\n") == content.rstrip("\n"):
        return SavedDocumentVersion(file=base, created=False, question_id=question.id)

    file = await file_service.save_generated_document(
        content.encode("utf-8"),
        name=base.name,
        mimetype=MARKDOWN_MIME_TYPE,
        revises_file_id=base.id,
    )
    await question_repo.add_generated_file(question_id=question.id, file=file)
    return SavedDocumentVersion(file=file, created=True, question_id=question.id)
