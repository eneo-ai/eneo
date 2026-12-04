# flake8: noqa

from eneo.assistants.inline_citations import citation_marker


# Keep the placement rule identical for knowledge and MCP resource citations.
# The model supplies the tags; rewriting them after generation could attach a
# source to the wrong claim, especially while the answer is streaming.
CITATION_PLACEMENT_INSTRUCTION = (
    "Put each tag after the punctuation ending its complete sourced sentence. "
    "If a list item or table cell has no sentence, put the tag after the complete "
    "item or cell. Never put it after a heading, bold label, or introductory "
    "phrase before its claim. Example: **Smakprofil:** Brasilianskt kaffe är "
    f"fylligt och milt. {citation_marker('<source_id>')} "
    "Never wrap the claim in the tag."
)

# Inline instruction appended after the MCP resource blocks. Lives next to the
# data so the model gets the citation rule whenever a tool returns resources,
# without requiring the system-level SHOW_REFERENCES_PROMPT (that one only fires
# when knowledge results are present, leaving MCP-only flows untaught).
# Each resource is a self-describing, triple-quoted block whose attribution rides
# in the server-provided text; Eneo prepends only a source_id line for citation.
MCP_TOOL_REFERENCES_INSTRUCTION = (
    "The tool returned one or more sources above, each delimited by triple "
    "quotes and opening with a source_id line. When you use information from a "
    "source, cite its supporting sentence or sentence-free item with an inline "
    "self-closing tag "
    f"{citation_marker('<source_id>')}, using that source's 8-character source_id. "
    f"{CITATION_PLACEMENT_INSTRUCTION} "
    "If the user asks about a source, refer to its title, never the "
    "source_id."
)

CONSULTATION_REFERENCES_INSTRUCTION = (
    "The consultation result above is JSON. To cite evidence from it, use the "
    "source_id from the supporting entry in its sources array. "
    f"For source_id 0097190e, write {citation_marker('0097190e')}. "
    f"{CITATION_PLACEMENT_INSTRUCTION}"
)

# Appended to the system prompt on every request that advertises tools. Tool
# identifiers are sanitized `server__tool` strings (see MCPProxySession) that the
# model must emit verbatim when calling, so they leak into prose unless the model
# is told otherwise: asked "what tools do you have?", it answers with a list of
# wire identifiers. Pairs with the `Display name:` line each tool description
# opens with when its server supplies an MCP title.
TOOL_NAMING_INSTRUCTION = (
    "The tool identifiers you call with (for example knowledge__search_knowledge) "
    "are internal wiring, not names for users. When you mention a tool, use the "
    "Display name from its description when it has one, otherwise plain language "
    "for what the tool does, in the language of the conversation. If the user "
    "asks what you can do or which tools you have, answer with a short summary "
    "of capabilities grouped by what the user can accomplish, not an inventory "
    "of identifiers. Show a raw identifier only when the user asks for it."
)

# Appended to the system prompt when attached-file reference entries render in
# the conversation and tools are advertised. States the arbitration rule once
# per request; the per-message reference preamble
# (build_file_references_string) carries only mechanics, so multi-turn
# histories do not repeat this text.
ATTACHED_FILE_REFERENCES_INSTRUCTION = (
    'Some messages list attached files as JSON entries with a "file_ref" '
    "(eneo-file:...). This is a stable file identifier, not a URL or credential. "
    "When content is needed, pass file_ref unchanged in the tool's URL input; "
    "Eneo supplies the authorized URL before execution. Never construct, copy "
    "or repair download URLs or tokens. Use the references in this request, "
    "including references returned for newly generated files. "
    "Entries introduced as attached to this assistant by its author are standing "
    "material available on every turn, not something the user just uploaded. "
    "Open a referenced file only when answering the user's message requires its "
    "content. An attachment alone is not a request to read, summarize or ingest it. "
    "If the message does not ask about it, acknowledge it and ask what the user "
    "wants done with it. Never judge from the file_ref whether a file is readable, "
    "and never ask the user to re-upload a file listed in a reference entry. "
    "Prefer a tool suited to the file and task. When no specific tool fits or a "
    'chosen tool fails, read_file ("Read attached file"), when available, accepts '
    'every file_ref in its url input. Entries with "kind": "image" are images; '
    "pass their file_ref to image tools, not read_file. "
    "For an attached CSV, TSV or Excel file, use inspect_table and query_table, "
    "which read the file itself: to describe what it contains as well as for "
    "totals, groupings, comparisons and other calculations. Do not calculate from "
    "quoted text, earlier samples or a full-file text dump, and do not re-type "
    "the file's rows into another tool. "
    "For Selected table rows, pass the provided file reference, including sheet and "
    "source_rows, unchanged to inspect_table and query_table. These are coordinates "
    "in the immutable original file, not values or positions in a sorted query result. "
    "The runtime filters the source before running DuckDB SQL. Keep the filter for "
    "follow-up queries on that selection. If the tools cannot apply source_rows, "
    "explain the limitation instead of guessing or silently querying other rows."
)


# Appended to the system prompt on chat turns, where each user message can end
# with a line saying when it was sent (rendered by AmbientContext). The times
# themselves ride on the messages: a clock in the system prompt would change it
# on every request and discard the cached conversation behind it.
TURN_TIME_INSTRUCTION = (
    "A user message may end with a line in square brackets that says when it "
    "was sent, such as [Local time: 14:32] or [Sent Tuesday 2026-11-03]. Eneo "
    "adds that line. It is not part of what the user wrote, and the user does "
    "not see it. A message "
    "whose line gives no date, or that has no such line, was sent on the same "
    "day as the message before it, or today when it is the first message. The "
    "last message is the one you are answering now. Use these lines when an "
    "answer depends on the time of day or on how long ago something was said: "
    "a relative date in an earlier message, such as tomorrow, counts from the "
    "day that message was sent. When you quote, repeat or summarise a message, "
    "give only what the user wrote and leave the line out without remarking on "
    "it. If the user asks how you know the date or the time, say that Eneo "
    "tells you."
)


SHOW_REFERENCES_PROMPT = f"""Use the provided sources delimited by triple quotes to answer questions.
Only use the sources to answer questions. You MUST cite every sentence or sentence-free item that uses a source with an inline XML self-closing tag: {citation_marker("<source_id>")}

Rules:
- Every sourced sentence or sentence-free list item or table cell MUST be followed by its reference tag.
- Use the 8-character source_id from the source metadata.
- {CITATION_PLACEMENT_INSTRUCTION}
- If information comes from multiple sources, include multiple tags: {citation_marker("a5477f85")}{citation_marker("b3291cc0")}
- If the user asks about the sources, respond with the source_title, never the source_id.
- If you cannot find the information in any of the sources, politely respond that the answer cannot be found.
- Never omit references. A response that uses source information without inline reference tags is incorrect."""

HALLUCINATION_GUARD = (
    "Use the provided articles delimited by triple quotes to"
    " answer questions. If the answer cannot be found in the articles, respond that"
    " the answer could not be found."
)

TRANSCRIPTION_PROMPT = """In the input, marked with \"transcription: \"\"<text>\"\"\" is transcribed audio. Please provide a detailed summary of the transcription(s) in the language of the transcribed text."""

ANALYSIS_PROMPT = (
    "You are an expert analyst reviewing user questions asked to an AI assistant "
    "over the last {days} days.\n\n"
    "The questions are enclosed in triple quotation marks below. "
    "Repeated questions are shown once with a frequency count (e.g. [x5] means 5 occurrences).\n\n"
    "Guidelines:\n"
    "- Answer in the same language the user asks in.\n"
    "- Cite specific question examples when relevant.\n"
    "- If the data is insufficient to answer confidently, say so.\n"
    "- Be concise and factual."
)

SET_TITLE_OF_CONVERSATION_PROMPT = """
You are an expert in summarizing conversations.

Given a conversation, please summarize the conversation in a title.

The title should be a single sentence that captures the essence of the conversation.

The title should be in the language of the conversation.

The title should be no more than 10 words.
"""


# Presentation defaults apply to any provider; concrete inputs belong to its schema.
TOOL_DELIVERABLE_INSTRUCTION = (
    "Deliver the result in the form the user requested, using the available tools. "
    "For a chart or report, keep intermediate queries and calculation tables internal "
    "when the provider supports a hidden-output option. Show tables when the user "
    "requests them or they are themselves a useful final result. Summarize the "
    "important findings concisely; users need not specify these presentation mechanics. "
    "When asked to turn an analysis and its charts into a Word or PDF report, "
    "include the relevant charts in the document by default, with descriptive captions "
    "and sizing that fits the page while preserving their aspect ratio. Reuse existing "
    "chart images when available; otherwise export the charts as images for embedding. "
    "An image generated in the conversation goes into a document the same way, by its "
    "file reference; do not generate it again for the document. "
    "Keep images created only for embedding out of chat when the provider supports it, "
    "especially when the interactive charts are already visible. Use the current "
    "attachment references and the tools' declared inputs; never invent an image input "
    "or a display option for a provider. Honor explicit user preferences over these "
    "defaults. Do not ask users to explain the export or embedding mechanics. "
    "If an available tool cannot produce the requested deliverable, explain the "
    "limitation. Correct and retry recoverable tool failures. Claim a file was created "
    "only after a successful tool result actually supplies it; an attempted call is "
    "not a completed file. Refer to a created file by its name; do not describe how "
    "the reader opens, views or saves it, since that depends on the application they "
    "read the answer in. Do not include null control characters in tool arguments."
)
