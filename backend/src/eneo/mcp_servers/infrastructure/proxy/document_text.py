"""The text of a Word or PDF document the assistant makes, kept as Markdown.

An assistant writes a document as Markdown whichever file it asks for. A call
that asks for a Word or PDF file has the provider render that text, and the
render can fail, or return a file Eneo refuses to store. The text is the
user's document either way. It joins the call's result as a Markdown file, so
it is shown beside the conversation, where it is read, revised and exported
like a document that was asked for as Markdown.
"""

import base64
import hashlib
import re
from typing import Any, cast
from urllib.parse import quote

from eneo.authentication.signed_urls import reference_file_ids
from eneo.files.model_file_references import HANDLE_PATTERN, file_handle
from eneo.mcp_servers.domain.entities.mcp_server import (
    DOCX_MIME_TYPE,
    MARKDOWN_MIME_TYPE,
    PDF_MIME_TYPE,
    generated_filename,
)

# The formats a provider renders the Markdown into, by the name a note gives them.
RENDERED_FORMATS: dict[str, tuple[str, str]] = {
    "docx": (DOCX_MIME_TYPE, "Word"),
    "pdf": (PDF_MIME_TYPE, "PDF"),
}

# An image the content places by the ID its ``images`` entry declares, on a
# line of its own (inside a quote or not).
_PLACED_IMAGE = re.compile(
    r"^(?P<indent>[ \t]*(?:>[ \t]*)*)!\[(?P<alt>[^\]\n]*)\]"
    r"\(image:(?P<id>[A-Za-z][A-Za-z0-9_-]{0,63})\)[ \t]*$",
    re.MULTILINE,
)
_HANDLE = re.compile(HANDLE_PATTERN + r"$")
_STARTS_WITH_TITLE = re.compile(r"\s*# ")


def _image_handles(images: object) -> dict[str, tuple[str, str]]:
    """Each declared image's file handle and caption, by its ID."""
    handles: dict[str, tuple[str, str]] = {}
    if not isinstance(images, list):
        return handles
    for entry in cast(list[object], images):
        if not isinstance(entry, dict):
            continue
        image = cast(dict[str, object], entry)
        image_id, url = image.get("id"), image.get("url")
        if not isinstance(image_id, str) or not isinstance(url, str):
            continue
        if _HANDLE.match(url):
            handle = url
        else:
            file_ids = reference_file_ids(url)
            if len(file_ids) != 1:
                continue
            handle = file_handle(next(iter(file_ids)))
        caption = image.get("caption")
        handles[image_id] = (
            handle,
            re.sub(r"\s+", " ", caption).strip() if isinstance(caption, str) else "",
        )
    return handles


def _with_placed_images(content: str, images: object) -> str:
    """The content with each image named by its file handle, as Eneo shows it.

    A Markdown document holds no bytes and no signed link: an image is a line
    naming the file, which Eneo shows to whoever may read it. An image whose
    file cannot be told from the call stays as its alt text.
    """
    handles = _image_handles(images)

    def place(match: re.Match[str]) -> str:
        found = handles.get(match["id"])
        if found is None:
            return f"{match['indent']}{match['alt']}"
        handle, caption = found
        escaped = re.sub(r'(["\\])', r"\\\1", caption)
        title = f' "{escaped}"' if escaped else ""
        line = f"{match['indent']}![{match['alt']}]({handle}{title})"
        if match["indent"]:
            return line
        # A paragraph of its own, whatever the lines around it hold.
        before, after = content[: match.start()], content[match.end() :]
        lead = "\n" if before and not re.search(r"(^|\n)[ \t]*\n$", before) else ""
        trail = "\n" if after and not re.match(r"\n[ \t]*(\n|$)", after) else ""
        return f"{lead}{line}{trail}"

    return _PLACED_IMAGE.sub(place, content)


def rendered_format(arguments: dict[str, Any]) -> str | None:
    """The file format a call renders its Markdown document into, if it does.

    The format the provider settles on: the one asked for, else Word with a
    template, else the format of the document the call revises.
    """
    format = arguments.get("format")
    content = arguments.get("content")
    if format is None and arguments.get("template") is not None:
        format = "docx"
    if format is None:
        format = _extension(_revised_filename(arguments))
    if format not in RENDERED_FORMATS:
        return None
    if not isinstance(content, str) or not content.strip():
        return None
    return cast(str, format)


def _revised_filename(arguments: dict[str, Any]) -> str | None:
    revises = arguments.get("revises")
    if not isinstance(revises, dict):
        return None
    filename = cast(dict[str, object], revises).get("filename")
    return filename if isinstance(filename, str) else None


def _extension(filename: str | None) -> str | None:
    if not filename or "." not in filename:
        return None
    return filename.rsplit(".", 1)[-1].lower()


def document_text(arguments: dict[str, Any]) -> str:
    """The call's document as the Markdown file a Markdown call would deliver."""
    title = arguments.get("title")
    text = _with_placed_images(cast(str, arguments["content"]), arguments.get("images"))
    if isinstance(title, str) and title.strip() and not _STARTS_WITH_TITLE.match(text):
        text = f"# {title.strip()}\n\n{text}"
    return text if text.endswith("\n") else f"{text}\n"


def document_text_filename(arguments: dict[str, Any], rendered: str | None) -> str:
    """The Markdown file's name: the rendered file's own, else the call's.

    The call's name is the one the provider would give the file: the filename
    asked for, else the revised document's, else the title.
    """
    if rendered:
        stem = rendered.rsplit(".", 1)[0] if "." in rendered else rendered
    else:
        revised = _revised_filename(arguments)
        named = (
            arguments.get("filename")
            or (revised.rsplit(".", 1)[0] if revised else None)
            or arguments.get("title")
        )
        stem = named if isinstance(named, str) and named.strip() else "document"
    return generated_filename(quote(f"{stem}.md", safe=""), MARKDOWN_MIME_TYPE)


def document_text_block(filename: str, text: str) -> dict[str, Any]:
    """The Markdown document as a file block, as the proxy admits one."""
    return {
        "type": "file",
        "data": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "mime_type": MARKDOWN_MIME_TYPE,
        "filename": filename,
    }


def document_text_key(filename: str, text: str) -> str:
    """Identifies a kept document, so a repeated call keeps it once."""
    return hashlib.sha256(f"{filename}\0{text}".encode("utf-8")).hexdigest()
