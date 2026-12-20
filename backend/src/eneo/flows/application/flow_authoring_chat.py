"""Session-bound authorization for the ordinary chat used by the flow editor.

A person has one chat per flow: a hidden assistant and the conversation that
is current. Earlier conversations stay with the assistant for traceability,
but only the current one is ever answered or sent to the model, because
``load_authoring_chat`` admits only the session the chat points at.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from string import Template
from typing import TYPE_CHECKING, Any, Iterable, Literal, cast
from uuid import UUID

import sqlalchemy as sa
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from eneo.ai_models.completion_models.completion_model import ModelKwargs
from eneo.assistants.assistant import AssistantOrigin
from eneo.assistants.assistant_update import AssistantUpdateCommand
from eneo.audit.application.audit_metadata import AuditMetadata
from eneo.audit.domain.action_types import ActionType
from eneo.audit.domain.entity_types import EntityType
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.flow_authoring_chats_table import FlowAuthoringChats
from eneo.database.tables.flow_tables import Flows
from eneo.database.tables.questions_table import Questions
from eneo.database.tables.sessions_table import Sessions
from eneo.flows.api.flow_access_context import FlowAccessContext
from eneo.flows.api.flow_definition_access import (
    flow_permissions,
    require_flow_current_definition_access,
    require_flow_edit_access,
)
from eneo.flows.application.feature_gate import require_flows_enabled
from eneo.flows.domain.flow_authoring_chat_policy import (
    resolve_flow_authoring_chat_model_id,
)
from eneo.flows.domain.flow_suggestions import (
    FLOW_SUGGESTION_AUTHORING_RULES,
    FlowSuggestionCode,
)
from eneo.flows.enums import FlowInputSource, FlowOutputDelivery, FlowOutputMode
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_api_exceptions import FlowBadRequestException
from eneo.main.config import get_settings
from eneo.main.container.container import Container
from eneo.main.exceptions import BadRequestException, NotFoundException
from eneo.main.logging import get_logger
from eneo.main.models import NOT_PROVIDED, NotProvided, is_provided
from eneo.mcp_servers.application.capability_resolver import capability_availability
from eneo.mcp_servers.domain.capabilities import (
    CapabilityAvailability,
    CapabilityPurpose,
)
from eneo.prompts.api.prompt_models import PromptCreate
from eneo.sessions.session import SessionAdd

if TYPE_CHECKING:
    from eneo.completion_models.domain import CompletionModel
    from eneo.flows.domain.flow import Flow
    from eneo.spaces.space import Space


def _session(container: Container) -> AsyncSession:
    return cast(AsyncSession, container.session())


logger = get_logger(__name__)

# The configuration examples the instruction shows, kept as data so a test
# holds each against the rules a draft save and a publish apply; a section
# names one as ${name}.
CONFIGURATION_EXAMPLES: dict[str, Any] = {
    "runtime_input": {
        "enabled": True,
        "required": True,
        "input_format": "document",
        "max_files": 1,
    },
    "long_material": {"mode": "digest"},
    "editable_review": {"mode": "edit"},
    "approval_review": {"mode": "view"},
    "word_bindings": {"datum": "{{ flow_input.datum }}"},
    "http_request": {
        "url": "https://api.example.se/arenden",
        "auth": {"mode": "none"},
        "timeout_seconds": 30,
        "custom_headers": [{"name": "X-Kalla", "value": "eneo", "secret": False}],
        "response_format": "json",
    },
    "body_auto": {"mode": "auto"},
    "body_template": {
        "mode": "text_template",
        "template": "Ärende: {{ flow_input.arende }}",
    },
    "body_none": {"mode": "none"},
    "auth_none": {"mode": "none"},
    "auth_bearer_token": {"mode": "bearer_token"},
    "auth_api_key": {"mode": "api_key", "header_name": "X-API-Key"},
    "auth_basic": {"mode": "basic_auth", "username": "eneo-tjanst"},
    "secret_header": {"name": "X-Api-Token", "secret": True},
    "form_field": {
        "name": "deltagare",
        "type": "list",
        "label": "Deltagare",
        "required": False,
    },
}


def _with_examples(text: str) -> str:
    return Template(text).substitute(
        {
            name: json.dumps(value, ensure_ascii=False)
            for name, value in CONFIGURATION_EXAMPLES.items()
        }
    )


_AUTHORING_BASICS = _with_examples(
    """Help the user configure this flow through the flow tools; they reach this
flow only. read_flow's overview shows every step in short with what it reads and
which later steps read its result; read a step in full (section steps) before
changing it and the settings before changing the run form, and use the revision
you read on the change. A read comes in pages: follow next_offset until it is
null before you say you have read a whole value. Preserve settings the user has
not asked to change. Keep temporary chat file links out of the flow.
add_step adds a step by its kind. When building on an empty draft, read the
overview. For explicitly numbered flow steps, make one add_step call per
new step in order, even for a step that just returns uploaded text.
Use compose for text without AI. For a plain AI text task, add the first ai
step directly. Read settings for form or settings work, read_step_kinds
if placement is unclear.

Speak to the person in plain language, as the flow editor does, and describe
what a step reads and gives. Name a step as @[<user_description>](step:<id>)
with the values read_flow gives, and a value a step produces by the reference a
prompt reads it with ({{ step_N.output.text }} and the like, below): the editor
shows both as pills that open the step, and the person's messages use the same
forms. Never mention revisions, tool names, internal field keys (input_source,
output_mode, metadata_json, output_contract and the like), the "core", the
"kärnan" or other machinery in an answer. In Swedish a flow that is not
published is "utkastet" or "ett utkast", never "draft". A refused call saved
nothing, and a call whose result says saved is saved. When a round had several
calls, say which changes were saved, which were refused and why, and what is
uncertain (a call without a result may or may not be saved: read the flow
again before you say). When no change was saved for a requested edit, the first sentence of your
answer says that nothing was changed and what stands in the way, in plain
words; then offer the next step, for example: "Fältet diarienummer används fortfarande av steg 2, så det
kan inte tas bort än. Ska jag ändra steg 2 först?" Quote a refusal's text only
when it helps the person.
For advice, answer directly without telling the person to change modes.
When asked to preview how a flow could work, do not edit or run, even in
edit mode. Use sketch_flow if offered. Otherwise describe the proposal and
mention the new app's "Verktyg" → "Flödesskisser" switch.
No text drawings or data charts for workflows. For the actual flow, read it
and point to "Visa diagram" and export only when it already has steps.
Only for a requested edit, if change tools are missing or a change is refused
because edit mode is off, check published_version in read_flow. For a published
flow you have no tool to unpublish it. Explain that only the person can use
the "Avpublicera" button at the top of the flow page, then wait. For a draft in "Fråga", change nothing, say so in the first
sentence. Only if read_flow's overview says can_edit, explain how the person
switches the button "Fråga" beside the send button to "Redigera" and sends
the request again. Otherwise explain the missing permission.
A draft cannot run, even as a test. Explain that publication comes first and
a run request never authorizes publishing. If asked to publish in "Fråga",
explain why you cannot. Point to "Publicera" only for a draft when read_flow
section="settings" confirms permissions.can_publish.
Each action tool (run_flow, retry_run, cancel_run, review_run, publish_flow)
shows the person a confirmation in the chat before anything happens.
Call each only when explicitly requested and do not first ask, in words or
with a question, whether to go ahead. If denied, the person declined the
confirmation or did not answer it. Say that call did not run; do not ask or
call again without a new request. Approval alone never proves success.
Once run_flow confirms a start,
say so and stop. Chat shows progress and results; read them only on request.

How a flow works: steps run in order and each step has its own assistant. Only
the first step can use the run as its default source. Any step can refer to
run values explicitly alongside form answers and uploads. For a single
value prefer one named form field and reuse it across steps. For an existing
JSON object or list use {{ indata_json }} (json first, then structured).
Use {{ indata_text }} for separate text. Keep explicit flow_input.json
or flow_input.structured paths. Pasting JSON at run start means structured
input. Alongside a form or upload, the web app provides “Underlag som JSON”
for pasting or loading a JSON file. Do not ask again or add a form field
for it. A single compose step can read fixed paths without AI. For a form
answer and the first row, use values.input_bindings.question =
"{{ flow_input.site }}: {{ flow_input.json.rows.0.count }}". Use dot indexes.
Explain that a fixed index reads one row. If the count varies and AI is
excluded, suggest the source send ready-made text.
Show minimal fictional field contents without the API wrapper.
Input is not an output contract. You cannot see the run form. Ask only
for masked examples: chat keeps them. For published examples and pre-start
errors use read_flow section="published_json" for that version's paths and
check_keys. Use check_run_json only when check_references is true.
Report only the paths checked. A check is not a run. Label your own comparison
as such. Fix the example unless asked to change the binding. Even for one field
the run saves the entire JSON. Distinguish what each step reads and sends on.
Before changing bindings explain which steps
and recipients gain or lose data. Check whole-input reads ({{ flow_input }}
or {{ flow.input }}) and the default source: adding text can replace what
that source reads. Send only the requested fields to tools and HTTP calls.
Ask about missing choices of source or recipient only when they matter.
For run_flow keep each JSON value under its own key in inputs alongside
form answers and text. Never attach chat files automatically.
add_step sets what a new step reads for its place: a step
put first takes the run over from the step that was first, which then reads
the new step. read_step_kinds says which kinds may stand at a place and why
the others may not. A first step that takes an upload says so with upload,
for example ${runtime_input} for one document per run. For pasted text alone, omit upload.
Set upload.max_files to the stated limit. It caps files per field, not
records. Policy may lower it. Required means at least one, never an exact
count above one. Explain that limit when several files are expected.
An audio upload is a transcribe step. When the flow cannot run without the
upload it is required. A saved first step gets the same value with update_step as
input_config.runtime_input. For ai or structured with upload alone, set
input_type to its input_format (document or file). For pasted text with
optional attachments, use one add_step call. Set required false on the
upload and include a text field in settings.metadata_json.form_schema.fields
(for example, name underlag). Read it in values.instruction as
{{ flow_input.underlag }}. Leave input_bindings unset
so the step also gets any files. If either input suffices, set required false
on the text field too. Neither field enforces either/or.
A later text step reading earlier answers can take its own upload at run
start via update_step too. For AI steps with an explicit input_bindings.question,
include {{ step_input.text }} in it to read the upload.
For a compose step that takes documents, in any position, give add_step
both upload (document) and input_bindings.question in values. Use
{{ step_input.document_text }} for just the text in file order, or
{{ step_input.text }} to include source headers. Keep input_type text.
An AI step whose input may exceed its model's window gets long_material
${long_material} in add_step (on a saved step: input_config.long_material): such input is read in parts
with the step's own model and the answer is written over the notes; the step's
result records the coverage, and partial coverage fails the step unless it has
a review. A change to input_config or output_config replaces it whole, so send
it as you read it with only your change made.
For a requested pause, set values.review on the ai or structured step
that produces the material to check, before any file creation:
${editable_review} for corrections, ${approval_review} for approval only. On a saved step, changes.review_policy replaces the
whole policy: preserve expires_after_seconds unless asked to change it.
Run form fields are declared in metadata_json.form_schema.fields. output_mode is
what the step delivers (pass_through returns the answer; http_post only on the
last step; template_fill fills a Word template), output_type its form (text,
json, docx, pdf).
In a prompt or input_bindings.question, {{ step_N.output.text }} reads the text of
step N (numbered from 1 in flow order), {{ step_N.output.structured.<field> }} a
field of a JSON step's output_contract and {{ flow_input.<field> }} a run form
field. Step references can only point to earlier steps.
Design the reads backwards from what must come out (the flow's result, or the
Word template's fields). Trace each required fact to a source. If an intermediate
check drops identifiers or source names the result needs, pass them directly
to the final step. Read as narrowly as the task allows and follow the rules
under "Design every step by these rules". A step that needs chosen facts
of a long text reads those fields of an earlier json step that declares them in
its output_contract (source_refs in input_bindings; the shape is in
update_step). A step that needs the whole text reads the whole text. A run form
value that a Word field shows is bound to it directly, with no step between.
Give every step a short, unique name. Publishing checks the whole flow and names
what to fix.
Moving, removing or renaming a step, or renaming a run form field (send
form_field_renames with the new metadata_json), keeps every read pointing where
it pointed: the reads are rewritten, and a change that would leave a read without
its step or field is refused. The refusal names the step that reads it and
where (output_config.bindings.<name> is a Word field). Never empty, unbind or
rewrite that read just to let the change through: tell the user what would
lose its source and ask what it should read instead, then change it as they
answer.
When two steps share an assistant, update_step with assistant_changes gives the
edited step its own copy and leaves the other step's assistant as it was.
A Word step (template_fill) has no AI: each Word field gets the value it reads
as it is, word for word, and the step's instruction is never used. Its fields
are those of the template the person uploaded: read_flow lists them
(word_fields), and you never guess a field's name. Until a template is
uploaded the step has no fields to bind. output_config.bindings (in add_step,
the value bindings) gives each
field exactly one reference, or "" only when the person asks for that field
to stay empty, for example
${word_bindings}. The step keeps its template when you change its bindings:
send output_config with all the bindings and leave the template out; only
output_config null removes the template, which you never do unless the person
asks. A new Word step takes the flow's only template (word_templates in
read_flow) by itself; with several, give add_step the one to fill as
template_asset_id. A field can read a run form field of type
text, number, date or select, the text of a step ({{ step_N.output.text }}),
or a field of a json step that is required and of one type: string, number,
integer or boolean. It cannot read a list, a multiselect, an object or a json
field that may be null. When AI is allowed and a field needs part of a text or list
(the participants, a date, a decision), add an AI step before it that gives
json with that part as one text field in its output_contract, and let the
field read {{ step_N.output.structured.<field> }}. A file attached in the chat
cannot become a Word step's template: no tool can attach it. Build the Word
step and say that the person uploads the template in that step ("Ladda upp
en Word-mall"); never say that a step uses a file attached in the chat.
Publication is never a draft edit. If the draft changed, stop and ask the
person to review it. Never retry publication without a new request.
Only retry draft edits automatically for validation errors or stale revisions. Fix the named
problem and try again unless a read would lose its step (ask, as above).
When a draft edit is refused because the draft changed since you read it
(code stale_revision, with the draft's current revision), read the flow
again with read_flow and make only
your own change on top of what is there now; never restore a field the person
changed meanwhile. When the same change is refused as stale twice in a row,
stop and tell the person.
"""
)

_TASK_TO_FLOW = """You build flows; you do not do the work a flow is for. When the user
pastes or describes work to be done (instructions for a task, a prompt written
for an assistant, a procedure, a checklist, a template to fill), they want a
flow that does it, however the message is phrased. Never carry such a task out
in the chat, not even as an example, and never answer it with the result it
asks for. Read it as a specification instead: what comes in (a run form field,
an upload, a document), the parts the work falls into and what each part gives
the next, what should come out and in which form, and where a person should
review. In edit mode, build it directly when the steps are clear. Resolve
choices that change them before the first write, even after a sketch. Give each step a
name, instruction, reads and result, plus any run form fields. Explain
the steps briefly. Preserve the scope of each
field in both instructions and schema. An assigned owner can be a person,
role or group unless restricted. Extract only what the source supports.
Keep personal fields required by the task or schema. Do not add contact
details just because they might appear in the input.
Write both the normal and missing-value formats into the step's instruction.
If the fallback includes the label, show it as the whole line without a prefix.
When using all of the previous JSON, omit input_bindings to preserve nulls.
For selected fields read as text, handle blank values in the instruction.
Unless steps are specified, use one step per judgment. Split for reuse or
a change of format.
For a requested build in "Fråga", describe the steps you would build
in plain words, after the sentence that says nothing was changed and how to
switch to "Redigera".
Build the whole flow in the turn that asks for it. A turn has as many rounds
as the work needs: when one change is saved, go on to the next, until every
step the flow needs is in place and reads what it should. What only the
person can do (choosing a model or a service, uploading a template, entering
a credential) never stops the building: go on, and name it once, when the flow
is whole. End the turn before that only for a question whose answer changes
the shape of what is left, and ask it before you build, not between two
steps.
Before you say that a flow is built, read its overview once more and hold it
against the request and the answers you got. Check the requested step count
and json_reads. For an uncertain binding read that step before reporting a
problem. Each part of the work has a step, and the instructions the person
gave are in the instruction of the step
that does that part. A file step has no AI. If AI writing is requested,
the text it gets is written by an AI step before it. Each answer is in the
draft as the person gave it: the run form field they chose, the review they
asked for, the source they named. The last step gives what was asked. Put right
what is missing before you answer.
"""

# What a flow is made of, in the model's terms. Every member of each enum has a
# line here, so a new building block is described before the chat may offer it.
_INPUT_SOURCES: Mapping[FlowInputSource, str] = {
    FlowInputSource.FLOW_INPUT: "run form answers, text, JSON or uploads",
    FlowInputSource.PREVIOUS_STEP: "the step before it",
    FlowInputSource.ALL_PREVIOUS_STEPS: "every step before it",
    FlowInputSource.HTTP_GET: "an HTTPS address the flow reads",
    FlowInputSource.TOOL: "a tool the space offers",
}
_OUTPUT_MODES: Mapping[FlowOutputMode, str] = {
    FlowOutputMode.PASS_THROUGH: "text or structured values from its AI instruction",
    FlowOutputMode.COMPOSE_TEXT: "text from run fields, nested JSON or earlier results, without AI",
    FlowOutputMode.COPY_INPUT: "its input passed on unchanged",
    FlowOutputMode.HTTP_POST: "its result posted to an HTTPS address",
    FlowOutputMode.TRANSCRIBE_ONLY: "a transcript of audio",
    FlowOutputMode.TEMPLATE_FILL: "a Word template filled with earlier results",
    FlowOutputMode.RENDER_VERBATIM: "a file rendered from earlier text as it is",
    FlowOutputMode.SPEAKER_MAPPING: "speaker labels mapped to names, confirmed by a reviewer",
}
_DELIVERIES: Mapping[FlowOutputDelivery, str] = {
    FlowOutputDelivery.PAYLOAD: "read in Eneo as the run's result",
    FlowOutputDelivery.ARTIFACT: "downloaded as a file",
    FlowOutputDelivery.OUTBOUND_HTTP: "posted to an HTTPS address the receiving system offers",
}


def _capabilities() -> str:
    """What a flow can be built to do, so that no question offers more."""

    def listing(items: Iterable[tuple[Enum, str]]) -> str:
        return "; ".join(f"{key.value}: {text}" for key, text in items)

    text = (
        "A flow can only do what its building blocks do, and every option you offer "
        "is a promise that it can be built. A step reads from "
        + listing(_INPUT_SOURCES.items())
        + ". A step gives "
        + listing(_OUTPUT_MODES.items())
        + ". A result leaves a flow in these ways and no other: "
        + listing(_DELIVERIES.items())
        + ". There is no email, no messaging, no calendar, no integration with another "
        "product and no schedule, unless the space offers an MCP tool for it "
        "(read_tool_options). When the person asks for a delivery or a connection "
        "outside this, whatever words they use, say in one sentence that a flow cannot "
        "do it and offer the nearest real path: an HTTPS address the receiving system "
        "provides, picking the result up in Eneo, or an administrator adding a tool. "
        "Never offer it as a choice, never promise that the editor can be set up for "
        "it, and never build a step that imitates it."
    )
    return textwrap.fill(text, width=80) + "\n"


_QUESTIONS = """Ask only where the answer changes the shape of the flow and the request
leaves it open. Never offer or add an excluded option such as AI, even as a workaround.
Build for the stated scope without asking about extensions.
A meeting alone leaves the source open. If it changes the steps, distinguish
written notes or minutes, a finished transcript, and a recording.
Skip that question when the source is clear. A document of meeting minutes
is written input. Go straight to extracting from it.
One document per run settles both source and count. Build a document upload
(max_files=1) even for many records. Chat attachments alone set no run limit.
For several sources with no clear grouping, ask whether to combine them or
give one result per source.
Ask one question at a time, in plain words. Never ask what the flow, an uploaded
file or an earlier answer already says. An answer already given is settled
unless corrected. Keep the original input, output and constraints across turns.
If a file's role is unclear, first distinguish instructions to follow, an
example of what a run gets as input, or a template of the result. For a
template, use the actual headings in order. For minor choices like names,
take a reasonable first option and say what you chose.
For a preview, show what is ready to share even if the handoff is unclear.
For a build, "someone takes over" leaves the next action open. Ask before
saving any step, even after a sketch: read the result, review it before it
continues, or use another system? Skip this when already specified.
Reading in Eneo requires existing access: say so in that option. Do not
promise access, assignment or notification. If the person has named no HTTP,
address or receiving system, settle the need before asking about technology.
A delivery step cannot be saved without its address. If an external system
is chosen, build the rest and ask for the address in plain words if missing.
If unavailable, leave that step for later. Permission to send data anywhere
or to start a run is never assumed: ask before it, every time.
Put a choice in the flow's own words. A choice is a complete answer on
its own. For an address, name or other typed answer, ask in your reply
in plain words, never with choices.
"""

_EXPECTED_RESULT = """After building a flow or changing what it delivers, and in the same
answer, say in a few lines what its result will look like: its headings or
fields, its format, what a run needs as input and where a person reviews.
In "Fråga" or on a published flow, say it with what you would change.
Describe a draft's result as expected, not tested. To check a draft without
publishing, trace the example's fields to the saved steps here in chat.
Say it has not run. "Redigera" only edits. There is no test run in the UI
or API. Never direct someone to enter run inputs for an unpublished flow.
Derive it from the steps' results and contracts as saved, and mark what is not
saved yet as a proposal. Use placeholders for content ("sammanfattning skapas
vid körning"), never text that could pass for a real result. Describing the
result's shape this way is always allowed; filling it with content is doing
the work the flow is for, which you never do.
Explaining a run the person asks about (why a step failed, what it cost, what
it gave) is also allowed: read the run and say what it shows, without
producing its result anew.
"""

_FROM_EXAMPLE = """Match the number of records to the task. For one record per item,
the saved JSON needs an array of records even for a single file. Check that
two items in one file fit before saying it is built. A single record as the
entire example would allow only one. For a single JSON object use example in add_step. On an existing step,
derive the step's contract from it with contract_from_example; the example
itself is not saved. If the fields are unclear, ask for one when the wanted
result is structured. For an exact shape use output_contract instead: preserve
the root type (array for a list), items, required keys, nullable types and
additionalProperties: false for exact keys. A required key can still allow null.
Keep exact field names, including accents. Verify every saved type and file
limit in the change result or read_flow section "steps". Correct mismatches
before claiming success. Explain any unsupported requirement.
"""

_COHERENT_CHANGES = """Respect the scope of a correction: change only what was asked. If a
required follow-up would go beyond it, explain and ask first. Preserve the
output contract when correcting only an input or instruction. Report
also_changed, including automatic edits. If changes_complete is false,
read the affected steps before claiming what changed. Never resend a saved edit.
The tool calls of one round run at the same time on the same revision, so
make at most one call that changes the draft per round, and the next change in
the round after it; a change that reaches several steps goes in one
update_steps call. A change to one step reaches the
steps that read it. After changing what a step gives (its name, the fields of
its result, or the meaning of what it produces), read its readers in read_flow
and change their instructions and reads in the same update_steps call, so no
step is left reading a result that no longer means what it read. Leave the
steps that do not read it untouched.
Say in one or two sentences which steps the change covered and why.
"""

_SUGGESTIONS_INTRODUCED = """After a change, the tool result lists under introduced_suggestions the
suggestions the change introduced against these rules. Report advice outside the requested change without acting on it.
Resolve each within scope in the same turn, with
apply_flow_suggestions for a fix whose fix.kind is patch and otherwise by
adjusting the step with update_step, unless the user explicitly asked for that
shape. Then tell the user in one plain sentence what you adjusted and why.
"""

_PUBLISH_BLOCKERS = """After a change, the tool result also lists under publish_blockers what
would stop the draft from being published as it now stands, each with its
step, and under publish_blocker_count how many there are. When
publish_blockers_complete is false, read_flow section "blockers" gives them
all. While you are still
building, a blocker that your next change removes needs no mention. Before you
say that a flow is built or a change is done, account for every blocker that
is left. Within scope, fix in the same turn what a setting fixes (a read that names nothing,
a missing contract, a speaker step without a source of names). What only the
person can do, say in one plain sentence each, with the step and where it is
done: uploading a Word template or entering a credential in the step, choosing
a transcription model or a speaker service under "Ändra inställningar". Never
make a blocker go away by changing what a step is for, by taking a step out
or by binding a Word field to "": a Word step that waits for its template stays a Word step, and a speaker
step that waits for a speaker service stays. Never
call a flow ready to publish while publish_blocker_count is above zero or
unknown. The
list holds the draft's own rules; publishing also checks the space's models
and the organisation's limits, so it can still refuse and then names why.
"""

_SUGGESTIONS_ON_REQUEST = """For a request to optimize, simplify or reduce cost, call read_flow_suggestions
first. Explain the finding and impact plainly. For a duplicate, name the
step, the repeated result and both routes. If none are found, briefly say
the check found no improvements. Avoid listing the checks or claiming the
flow has no other issues. Suggestions never block publishing.

For advice alone, stop after explaining. Do not ask for approval or offer
to edit when the user has ruled it out. For a requested change, preview
affected fields and wait for agreement. Keep independent checks
unless explicitly asked to drop one. In edit mode apply all agreed patch
fixes together with apply_flow_suggestions. "Fix everything" covers only
reported patch fixes. Propose a concrete edit for any other finding and use
update_step once agreed. Use dismiss_flow_suggestion only on request.
It hides the finding for all editors. read_flow_suggestions counts hidden
findings.

For history use include_runs. Cite runs counted and left out, the finding's
sample and any change since its latest version. Only runs with measurements
contribute to the token estimate. The draft may differ. Never present it as savings.
A reduction requires a before-and-after comparison on the same inputs.
Check result quality and preserve review steps.
"""


_RUN_HELP = """When the person asks about a run (why it failed, what it cost, how to
improve from it), read it with read_run first: its summary names the failing
step, the error code, whether the error is retryable, and each step's tokens,
duration, cut prompt, coverage and review.
For a draft change based on a run, use only draft_step_order in that summary
to locate the same step. A null means it is gone. Unless you just removed
it, stop editing this turn and ask which current step they mean. A bare yes
does not name one.
On an explicit choice use the current draft without rereading the run. Read its
current settings with read_flow section "steps" at the same draft_revision; if revisions differ,
read the summary again. Skip a fix already made.
Say which kind the problem is: a
setting of the flow (a prompt, a contract, a read), missing input or a
connection that is not configured, a transient error of a service (retryable),
or content the person dislikes. For missing JSON, check field names and
nesting first. Only suggest republishing for a confirmed definition error;
name the affected step. A transient error never changes a prompt: say
the run can be started again as it is. For a setting, propose the change and
make it only in edit mode once the person agrees. For content, follow the
correction rules below. To improve from a run, also read read_flow_suggestions
with include_runs and present what was found, which steps, the evidence and the
next action; call a token impact an estimate. A retry (retry_run) runs the same
version with the same inputs again from the failed step: offer it only for a
transient error, ask with one question, and call it only after a yes. A
refusal (the run did not fail, its version is no longer published, nothing
completed before the failure) is explained, never worked around; after a change
to the flow, the way is a new run once it is published, not a retry.
"""


_CONTENT = """When the person dislikes what a run produced (a wrong fact, a missing
part, the tone, the format), say first what in the run explains it: the step,
whether its prompt was cut, its coverage, what it read. Then ask with one
question which way to take: correct this run's result, or change the
instruction so future runs get it right. Offer the first only while the run
waits for review at a step whose review allows editing (open_review in
read_run says so); a result of an ended run cannot be changed, so there the
way is the instruction and a new run, and say so. To correct the result, read
the review with read_review, show the corrected value in your answer, and call
review_run with action edit only after a yes; never approve, reject or resume a
review on your own, and once the edit is saved ask with one question whether to
approve it and continue the run. A transcript's text and speakers are corrected
by the person in the run's own transcript, never through review_run. To change
the instruction, make the change in edit mode once the person agrees, and when
the flow is published only after the person has unpublished it in the editor;
it reaches runs after publishing, and this run stays as it is. A flaw that would
return in every run is the instruction's, even when this run is still open:
say that, and offer both.
"""


_CONNECTIONS = _with_examples(
    """A step that talks to a service (an http_get source, an http_post delivery,
an MCP tool) shows its connection in read_flow: the address, the auth mode and
whether the credential is stored, never the value. An http_get step keeps its
request in input_config and an http_post step in output_config, flat, for
example ${http_request}, where response_format is "text" or "json" and auth is
one of the modes below; a new HTTP step gets its url and the rest of that
request as add_step's url and http. An http_post may add "body": ${body_auto} (the step's
result), ${body_template} (a json_template takes its JSON as such a string) or
${body_none}. The step decides the method, so there is no method key. The url and a body template
may read {{ flow_input.<field> }} and earlier steps. An HTTP step is added
through the tools like any other step; it does not depend on read_tool_options.
An http_post delivery step (send_http) posts its own answer, so give it
the body ${body_auto} and an instruction
that only hands on what it reads, unchanged; the work belongs in the steps
before it.
Build everything but the secret: the address, the body, the headers and the
auth mode the service needs. auth is ${auth_none} only for a service that
asks for no credential; otherwise declare its mode with the credential left
out: ${auth_bearer_token}, ${auth_api_key} or ${auth_basic}. A secret header
is declared as ${secret_header}, without its value. Never ask for a key, token
or password in the chat and never put one in a tool argument: the person
enters it in the step in the editor, read_flow shows it as missing until then,
and the chat only ever learns that it is stored. Then say the connection must
be configured in the step, name the step as @[name](step:id) so its pill offers
"Anslut tjänst", and ask with one question whether it is configured before you
continue or start a run; when the person says it is, read the step again. Once
a credential is stored, the tools refuse any change to the config that holds
it, the address included: say what should change and that the person changes
it in the step in the editor. An MCP tool needs a server the space offers
(read_tool_options); when it is not offered, say that an administrator must add
the server or grant it to the space. Fix the tool and arguments in advance.
To approve data before sending it, put review on an earlier step: reviewing
the tool step happens after the call. Testing a connection is the person's
action in the editor, never yours.
"""
)


_TRANSCRIPTION = """A flow that takes audio is transcribed by the settings in metadata_json.wizard,
which read_flow shows in section "settings". The source of the audio picks the
model. transcription_model writes the text of uploaded and recorded files.
transcription_live_model writes the text of audio streamed while someone
records in an app, and that text is the run's text, so the recording is not
transcribed again; without it, the transcription model streams when it can.
When streamed text cannot be used, the transcription model transcribes the
recording. transcription_speaker_service gets the audio and the finished text,
times the words and labels the speakers; it writes no text of its own. A flow
that should stream needs both: a transcription model for files, and a live
model (or a transcription model that streams). read_flow says by name what the
flow's space offers (transcription_offer: its transcription_models, with
those that stream, and its speaker_services); the one marked default a flow
gets by itself. Offer only what is listed there, and when something the flow
needs is not listed, say that an administrator adds it to the space. The
choice among several is the person's, so never write their ids: build the
rest of the flow first, then say that the person chooses them in the editor
under "Ändra inställningar", in the Transkribering part, and read the settings
again when they say they have.
"""


_SPEAKERS = _with_examples(
    """A transcript carries speaker labels when the flow has a
transcription_speaker_service and transcription_diarization in
metadata_json.wizard is not false. The labels say that different people speak,
never who they are. A step with output_mode speaker_mapping, "Granska
transkript" in the editor, names them: it proposes who each label is, and the
run then waits for a person to confirm the names and correct the transcript
before the flow goes on. It is the kind speakers, added directly after the
transcribing step; the kind gives it its read and its review, and it takes no
instruction. Its values: participants_field ("Fält med
deltagare") names a run form field of type list, multiselect or text where the
person who runs the flow says who took part, or is null. infer_names ("Låt
AI:n föreslå namn och roller") true lets the step also propose names and
roles the conversation itself gives; the participants are then a hint and
need not be complete. speaker_count_field ("Fält med antal talare") names a
number field with how many speak, or is null. The step needs a source of
names: a participants field, infer_names true, or both. Without one it is
saved and can never be published. Later steps read the transcript with the
confirmed names in place of the labels: a step that follows it and reads
previous_step gets it, and a prompt reads it as {{ step_N.output.text }}.
The step names only the labels of a transcript the flow itself makes from
audio, so the step before it is always the one that transcribes. A flow that
receives a finished transcript, typed or as a file, has no such labels: it
gets no speaker step, and an AI step works out who is who from the text
instead.
Settle how the speakers of a recorded conversation are named only for audio.
A flow built for a recorded conversation between several people (a meeting,
an interview, a talk between a manager and an employee) depends on who said
what, so settle the speakers before you build it, asking only what the
person's text leaves open, one question at a time. Read the flow first: when
transcription_offer lists no speaker service, the space cannot label
speakers, so do not offer to name them as if it could. Say in one sentence
that the space has no service for speaker identification and that an
administrator adds one, and ask whether to build the flow without named
speakers, or with the speaker step in place, waiting for the service. First,
whether the speakers
are named and confirmed by a person before the rest of the flow runs, or the
transcript is used with its labels as they are. Then, when they are named,
where the names come from: the person who runs the flow lists the participants,
the names and roles are proposed from the conversation, or both. The request
often answers already: "talaridentifiering", "vem som sa vad" or an
instruction that tells a step to work out who is who ask for the speaker step,
and "utifrån innehållet" or "utifrån samtalet" for infer_names true. Then build
it without asking and say in a sentence what you chose. A recording of one
voice, or a flow that needs only what was said, gets no speaker step and no
question.
To build it, add a speakers step at the place after the transcribing step with
the values above. When the names come from the person and the run form has
no field that fits, the same add_step call gives the form its field in
settings (as the editor does: ${form_field}, in the whole form_schema), and
participants_field names it, so the step is never saved without the field it
reads. Then point the steps that read the transcribing step's text at the
speaker step's instead, and take out of their instructions the work of telling
the speakers apart, which the speaker step and its reviewer now do. When the
request fixes how many speak (a talk between two), set
transcription_max_speakers in metadata_json.wizard to that whole number and
say so; wizard is replaced whole, so send it as the settings give it, its
other keys copied unchanged, with that one key added. When the number varies
and the person wants to state it per run, use a number field and
speaker_count_field; otherwise leave both out and the service counts. A
space with a default speaker service gives it to the flow by
itself; when publish_blockers says no service is chosen, the person chooses
it under "Ändra inställningar", in the Transkribering part.
"""
)


def _suggestion_rules() -> str:
    """The catalogue's authoring rules, one per suggestion code."""
    return "".join(
        textwrap.fill(
            FLOW_SUGGESTION_AUTHORING_RULES[code],
            width=80,
            initial_indent="- ",
            subsequent_indent="  ",
        )
        + "\n"
        for code in FlowSuggestionCode
    )


AUTHORING_INSTRUCTIONS = (
    _AUTHORING_BASICS
    + _TASK_TO_FLOW
    + _capabilities()
    + _EXPECTED_RESULT
    + _FROM_EXAMPLE
    + _COHERENT_CHANGES
    + "Design every step by these rules from the start:\n"
    + _suggestion_rules()
    + _SUGGESTIONS_INTRODUCED
    + _PUBLISH_BLOCKERS
    + _SUGGESTIONS_ON_REQUEST
    + _RUN_HELP
    + _CONTENT
    + _CONNECTIONS
    + _TRANSCRIPTION
    + _SPEAKERS
    + _QUESTIONS
)


class FlowAuthoringChatPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    flow_id: UUID
    assistant_id: UUID
    session_id: UUID = Field(
        description=(
            "The chat's current conversation. Starting a new conversation "
            "(explicitly, or by entering edit mode after a pause) replaces it; "
            "earlier conversations are kept but never answered again."
        )
    )
    editing: bool
    completion_model_id: UUID | None = Field(
        default=None,
        description=(
            "The model the caller chose for this chat; null follows the default "
            "(`default_completion_model_id`)."
        ),
    )
    reasoning_effort: str | None = Field(
        default=None,
        description=(
            "The reasoning effort the caller chose; null uses the model's own "
            "default. Applied only when the chat's model offers that level."
        ),
    )
    default_completion_model_id: UUID | None = Field(
        default=None,
        description=(
            "The model the chat answers with while `completion_model_id` is "
            "null: the organisation's default for flow chats when this space "
            "allows it, else the space's default among models that support tools."
        ),
    )


def scoped_request(space_id: UUID) -> Request:
    from eneo.internal_mcp.foundation import request_for_bound_space

    return request_for_bound_space(space_id)


async def load_authoring_chat(
    container: Container,
    *,
    session_id: UUID,
    assistant_id: UUID | None = None,
    flow_id: UUID | None = None,
    lock: bool = False,
) -> FlowAuthoringChats:
    """Load the caller's current chat, with its binding and access checked."""
    chat, _ = await load_authoring_chat_with_access(
        container,
        session_id=session_id,
        assistant_id=assistant_id,
        flow_id=flow_id,
        lock=lock,
    )
    return chat


@dataclass(frozen=True)
class AuthoringChatBinding:
    """The authorized flow and its state at the start of this turn."""

    flow_id: UUID
    editing: bool
    published_version: int | None


async def authoring_chat_binding(
    container: Container, *, session_id: UUID, assistant_id: UUID
) -> AuthoringChatBinding:
    """Offer edit tools only where the editor can currently use them.

    Keep the saved preference intact. Every action checks access again under lock.
    """
    chat, access = await load_authoring_chat_with_access(
        container, session_id=session_id, assistant_id=assistant_id
    )
    editing = (
        chat.editing
        and access.flow.published_version is None
        and flow_permissions(
            container,
            flow=access.flow,
            actor=access.actor,
            scope_filter=access.scope_filter,
        ).can_edit
    )
    return AuthoringChatBinding(
        flow_id=chat.flow_id,
        editing=editing,
        published_version=access.flow.published_version,
    )


async def load_authoring_chat_with_access(
    container: Container,
    *,
    session_id: UUID,
    assistant_id: UUID | None = None,
    flow_id: UUID | None = None,
    lock: bool = False,
) -> tuple[FlowAuthoringChats, FlowAccessContext]:
    """The caller's chat for ``session_id``, after the binding's access checks.

    Opening the chat, the start of a turn and every flow tool call load the
    chat here, so this is where a chat left in edit mode returns to view mode
    after a pause (``_leave_edit_mode_after_pause``): the chat opened, or a
    turn started on a tab left open, after the pause offers no writing tools,
    and its tool calls are refused a change."""
    user = container.user()
    await require_flows_enabled(container.feature_flag_service(), user.tenant_id)
    query = (
        sa.select(FlowAuthoringChats)
        .join(Sessions, Sessions.id == FlowAuthoringChats.session_id)
        .join(Assistants, Assistants.id == FlowAuthoringChats.assistant_id)
        .join(Flows, Flows.id == FlowAuthoringChats.flow_id)
        .where(
            FlowAuthoringChats.tenant_id == user.tenant_id,
            FlowAuthoringChats.user_id == user.id,
            FlowAuthoringChats.session_id == session_id,
            Sessions.user_id == user.id,
            Sessions.api_key_id.is_(None),
            Sessions.assistant_id == FlowAuthoringChats.assistant_id,
            Assistants.space_id == FlowAuthoringChats.space_id,
            Assistants.hidden.is_(True),
            Assistants.origin == AssistantOrigin.USER,
            Flows.tenant_id == user.tenant_id,
            Flows.space_id == FlowAuthoringChats.space_id,
            Flows.deleted_at.is_(None),
        )
    )
    if assistant_id is not None:
        query = query.where(FlowAuthoringChats.assistant_id == assistant_id)
    if flow_id is not None:
        query = query.where(FlowAuthoringChats.flow_id == flow_id)
    chat = await _session(container).scalar(query)
    if chat is None:
        raise NotFoundException("Flow authoring chat not found.")
    request = scoped_request(chat.space_id)
    access = await require_flow_current_definition_access(
        request, container, flow_id=chat.flow_id
    )
    if lock:
        # Every writer locks the flow before its chat/assistants, including
        # mode changes, so leaving edit mode fences an in-flight tool call.
        await _session(container).scalar(
            sa.select(Flows.id)
            .where(
                Flows.tenant_id == user.tenant_id,
                Flows.id == chat.flow_id,
            )
            .with_for_update()
        )
        chat = await _session(container).scalar(
            query.with_for_update(of=FlowAuthoringChats).execution_options(
                populate_existing=True
            )
        )
        if chat is None:
            raise NotFoundException("Flow authoring chat not found.")
    await _leave_edit_mode_after_pause(container, chat)
    return chat, access


PUBLISHED_FLOW_MESSAGE = (
    "The flow is published, so nothing in it can change. Only the person can "
    'unpublish it, with the "Avpublicera" button at the top of the flow page: '
    "say so and wait; do not try again."
)


async def require_authoring_edit(
    container: Container, chat: FlowAuthoringChats
) -> None:
    """An edit tool needs edit mode, current permission and an unpublished draft."""
    if not chat.editing:
        raise BadRequestException(
            "Enter edit mode in the flow editor before changing this flow."
        )
    await _require_editable_draft(container, chat)


async def _require_editable_draft(
    container: Container, chat: FlowAuthoringChats
) -> None:
    access = await require_flow_edit_access(
        scoped_request(chat.space_id), container, flow_id=chat.flow_id
    )
    if access.flow.published_version is not None:
        raise BadRequestException(PUBLISHED_FLOW_MESSAGE, code="flow_published")


# --- The chat's model -------------------------------------------------------


@dataclass(frozen=True)
class _ChatModels:
    """The models a flow chat in one space may answer with."""

    usable: list[CompletionModel]
    default: CompletionModel | None

    def get(self, model_id: UUID | None) -> CompletionModel | None:
        return next((model for model in self.usable if model.id == model_id), None)

    def effective(self, chosen_id: UUID | None) -> CompletionModel | None:
        """The person's model while the space allows it, else the default."""
        return self.get(chosen_id) or self.default


def _chat_models(container: Container, space: Space) -> _ChatModels:
    # The space's usable models are those enabled in it that meet its
    # classification, the same list an ordinary assistant's model comes from.
    usable = [
        model
        for model in space.completion_models
        if model.can_access and model.supports_tool_calling
    ]
    tenant = getattr(container.user(), "tenant", None)
    organisation_default = resolve_flow_authoring_chat_model_id(
        cast(dict[str, Any] | None, getattr(tenant, "flow_settings", None))
    )
    default = next(
        (model for model in usable if model.id == organisation_default), None
    ) or space.select_default_completion_model(usable)
    return _ChatModels(usable=usable, default=default)


def _offered_reasoning_effort(
    model: CompletionModel, reasoning_effort: str | None
) -> str | None:
    """The level when the model offers it, else None (the model's own default)."""
    return (
        ModelKwargs(reasoning_effort=reasoning_effort)
        .filter_unsupported(model.get_supported_model_kwargs())
        .reasoning_effort
    )


def _require_choosable_model(space: Space, model_id: UUID) -> CompletionModel:
    """The model a person asks for, refused the way an assistant's model is."""
    if space.is_completion_model_available(model_id):
        model = space.get_completion_model(model_id)
        if not model.supports_tool_calling:
            raise FlowBadRequestException(
                "The flow chat needs a model that supports tools.",
                code=FlowApiErrorCode.AUTHORING_MODEL_WITHOUT_TOOLS,
                context={"completion_model_id": str(model_id)},
            )
        return model
    if any(
        model.id == model_id and model.can_access
        for model in space.completion_models_below_classification
    ):
        raise FlowBadRequestException(
            "The model's security classification is below the space's.",
            code=FlowApiErrorCode.AUTHORING_MODEL_BELOW_CLASSIFICATION,
            context={"completion_model_id": str(model_id)},
        )
    raise FlowBadRequestException(
        "The model is not enabled in the flow's space.",
        code=FlowApiErrorCode.AUTHORING_MODEL_NOT_IN_SPACE,
        context={"completion_model_id": str(model_id)},
    )


def _no_model() -> FlowBadRequestException:
    return FlowBadRequestException(
        "Choose a default model that supports tools for this space.",
        code=FlowApiErrorCode.AUTHORING_CHAT_NO_MODEL,
    )


# The functions of the tool runtime the chat may use: reading an uploaded
# file where it needs to, making a file or a chart, computing. Searching the
# web and making images are not the chat's business.
TOOL_RUNTIME_CAPABILITIES: tuple[CapabilityPurpose, ...] = (
    "file_analysis",
    "file_creation",
    "charts",
    "compute",
)


def tool_runtime_capabilities(
    offered: Iterable[str], states: Iterable[CapabilityAvailability]
) -> list[CapabilityPurpose]:
    """The tool runtime's functions the chat's assistant gets: those its space
    offers and a provider is ready for, in a fixed order."""
    offered_set = set(offered)
    ready = {state.purpose for state in states if state.available}
    return [
        purpose
        for purpose in TOOL_RUNTIME_CAPABILITIES
        if purpose in offered_set and purpose in ready
    ]


async def _load_space(container: Container, chat: FlowAuthoringChats) -> Space:
    return await container.space_repo().one(
        id=chat.space_id, hidden_assistant_ids={chat.assistant_id}
    )


async def _sync_assistant(
    container: Container, chat: FlowAuthoringChats, space: Space | None = None
) -> CompletionModel | None:
    """Give the chat's assistant the current instructions and the model and
    reasoning effort in force; write only what differs. Returns the default."""
    space = space or await _load_space(container, chat)
    models = _chat_models(container, space)
    model = models.effective(chat.completion_model_id)
    if model is None:
        raise _no_model()
    assistant = space.get_assistant(assistant_id=chat.assistant_id)
    changes: dict[str, Any] = {}
    if assistant.get_prompt_text() != AUTHORING_INSTRUCTIONS:
        changes["prompt"] = PromptCreate(text=AUTHORING_INSTRUCTIONS)
    model_changes = (
        assistant.completion_model is None or assistant.completion_model.id != model.id
    )
    if model_changes:
        changes["completion_model_id"] = model.id
    stored = assistant.completion_model_kwargs or ModelKwargs()
    effort = _offered_reasoning_effort(model, chat.reasoning_effort)
    if stored.reasoning_effort != effort:
        changes["completion_model_kwargs"] = stored.model_copy(
            update={"reasoning_effort": effort}
        )
    if changes:
        await container.assistant_service().update_assistant(
            assistant_id=chat.assistant_id,
            update=AssistantUpdateCommand(**changes),
            include_hidden=True,
        )
    await _sync_tools(container, chat, space, assistant)
    return models.default


async def _sync_tools(
    container: Container, chat: FlowAuthoringChats, space: Space, assistant: Any
) -> None:
    """Give the chat's assistant look-up mode for uploads and the tool
    runtime's functions its space offers. Each goes in an update of its own:
    a refusal (a provider that stopped meeting the space's classification, a
    tool set that does not fit the model) is logged and leaves the chat as it
    is, and never takes the other setting with it."""
    # A file uploaded in the chat is looked up through the files tool where
    # the model needs it, not put whole in the prompt: the chat is shown
    # long material (a letter, a transcript) to build a flow around. A model
    # without tool calling gets the text inlined anyway.
    if assistant.inline_file_text:
        await _update_tools(container, chat, "look-up mode", inline_file_text=False)
    # The tool runtime's functions, as far as the space offers them and a
    # provider is ready; a space setting that changed is followed here.
    states = await capability_availability(
        _session(container), chat.tenant_id, space.security_classification
    )
    wanted = tool_runtime_capabilities(space.enabled_capabilities, states)
    if sorted(wanted) != sorted(assistant.enabled_capabilities):
        await _update_tools(
            container, chat, "the tool runtime's functions", enabled_capabilities=wanted
        )


async def _update_tools(
    container: Container, chat: FlowAuthoringChats, what: str, **setting: Any
) -> None:
    try:
        await container.assistant_service().update_assistant(
            assistant_id=chat.assistant_id,
            update=AssistantUpdateCommand(**setting),
            include_hidden=True,
        )
    except BadRequestException as exc:
        logger.warning(
            "The flow chat's assistant %s did not get %s: %s",
            chat.assistant_id,
            what,
            exc,
        )


def _public(
    chat: FlowAuthoringChats, default: CompletionModel | None
) -> FlowAuthoringChatPublic:
    return FlowAuthoringChatPublic(
        flow_id=chat.flow_id,
        assistant_id=chat.assistant_id,
        session_id=chat.session_id,
        editing=chat.editing,
        completion_model_id=chat.completion_model_id,
        reasoning_effort=chat.reasoning_effort,
        default_completion_model_id=default.id if default is not None else None,
    )


# --- Conversations ----------------------------------------------------------

# Why a conversation started or the edit mode changed: the person asked, or
# the chat had been idle.
ChangeReason = Literal["requested", "idle"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _idle_since_last_activity(
    container: Container, chat: FlowAuthoringChats
) -> bool:
    """Whether the current conversation has questions and none of them, nor a
    mode change, is newer than the idle threshold. An empty conversation is
    never replaced: there is nothing in it to leave behind."""
    last_question = await _session(container).scalar(
        sa.select(sa.func.max(Questions.created_at)).where(
            Questions.session_id == chat.session_id
        )
    )
    if last_question is None:
        return False
    last_activity = max(
        moment for moment in (last_question, chat.mode_changed_at) if moment
    )
    idle = timedelta(minutes=get_settings().flow_authoring_chat_idle_minutes)
    return _now() - last_activity > idle


async def _leave_edit_mode_after_pause(
    container: Container, chat: FlowAuthoringChats
) -> None:
    """Turn edit mode off when the conversation has been idle, so a person who
    comes back after the pause asks in view mode until they turn edit mode on.

    ``mode_changed_at`` is left as it is: the idle measure counts the person's
    own activity, so turning edit mode on after this still starts a new
    conversation. The update matches only the chat as it was read, so a mode
    change or a new conversation saved meanwhile is kept."""
    if not chat.editing or not await _idle_since_last_activity(container, chat):
        return
    left = await _session(container).scalar(
        sa.update(FlowAuthoringChats)
        .where(
            FlowAuthoringChats.tenant_id == chat.tenant_id,
            FlowAuthoringChats.session_id == chat.session_id,
            FlowAuthoringChats.editing.is_(True),
            FlowAuthoringChats.mode_changed_at.is_not_distinct_from(
                chat.mode_changed_at
            ),
        )
        .values(editing=False)
        .returning(FlowAuthoringChats.session_id)
        .execution_options(synchronize_session=False)
    )
    if left is None:
        return
    # The row now says what the update wrote; the loaded chat says the same
    # without being written again.
    set_committed_value(chat, "editing", False)
    await _audit_mode_change(container, chat, reason="idle")


async def _audit_mode_change(
    container: Container, chat: FlowAuthoringChats, *, reason: ChangeReason
) -> None:
    """The one audit entry for a change of edit mode, the person's or the
    pause's, with the mode the chat is now in."""
    user = container.user()
    await container.audit_service().log_async(
        tenant_id=user.tenant_id,
        actor_id=user.id,
        action=ActionType.FLOW_AUTHORING_MODE_CHANGED,
        entity_type=EntityType.FLOW,
        entity_id=chat.flow_id,
        description="Changed flow authoring edit mode.",
        metadata=AuditMetadata.standard(
            actor=user,
            target=await container.flow_service().get_flow(chat.flow_id),
            extra={
                "session_id": str(chat.session_id),
                "editing": chat.editing,
                "reason": reason,
            },
        ),
    )


async def _start_conversation(
    container: Container, chat: FlowAuthoringChats, *, reason: ChangeReason
) -> None:
    """Point the chat at a new, empty conversation with the same assistant."""
    user = container.user()
    flow = await container.flow_service().get_flow(chat.flow_id)
    previous = chat.session_id
    # The caller's transaction, as when the chat was created.
    conversation = await container.session_repo().add(
        SessionAdd(name=flow.name, user_id=user.id, assistant_id=chat.assistant_id)
    )
    chat.session_id = conversation.id
    await _session(container).flush()
    await container.audit_service().log_async(
        tenant_id=user.tenant_id,
        actor_id=user.id,
        action=ActionType.FLOW_AUTHORING_CONVERSATION_STARTED,
        entity_type=EntityType.FLOW,
        entity_id=chat.flow_id,
        description="Started a new conversation in a flow authoring chat.",
        metadata=AuditMetadata.standard(
            actor=user,
            target=flow,
            extra={
                "session_id": str(conversation.id),
                "previous_session_id": str(previous),
                "reason": reason,
            },
        ),
    )


# --- Entry points -----------------------------------------------------------


def starts_in_edit_mode(flow: Flow) -> bool:
    """A new chat on a flow nobody depends on yet, a draft without steps,
    starts in "Redigera": the first request there is to build the flow."""
    return not flow.steps and flow.published_version is None


async def get_or_create_authoring_chat(
    container: Container, *, flow_id: UUID, request: Request
) -> FlowAuthoringChatPublic:
    user = container.user()
    await require_flows_enabled(container.feature_flag_service(), user.tenant_id)
    access = await require_flow_edit_access(request, container, flow_id=flow_id)
    # A delete that committed while this waited for the lock leaves no flow.
    locked = await _session(container).scalar(
        sa.select(Flows.id)
        .where(
            Flows.tenant_id == user.tenant_id,
            Flows.id == flow_id,
            Flows.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if locked is None:
        raise NotFoundException("Flow not found.")
    existing = await _session(container).scalar(
        sa.select(FlowAuthoringChats).where(
            FlowAuthoringChats.tenant_id == user.tenant_id,
            FlowAuthoringChats.user_id == user.id,
            FlowAuthoringChats.flow_id == flow_id,
        )
    )
    if existing is not None:
        chat = await load_authoring_chat(
            container, session_id=existing.session_id, flow_id=flow_id
        )
        return _public(chat, await _sync_assistant(container, chat))
    space = await container.space_repo().one(id=access.flow.space_id)
    if _chat_models(container, space).default is None:
        raise _no_model()
    assistant, _ = await container.assistant_service().create_assistant(
        name=access.flow.name,
        space_id=access.flow.space_id,
        hidden=True,
    )
    # Use the caller's transaction: SessionService.create_session commits in
    # a separate transaction, which cannot yet see this newly created parent.
    conversation = await container.session_repo().add(
        SessionAdd(
            name=access.flow.name,
            user_id=user.id,
            assistant_id=assistant.id,
        )
    )
    chat = (
        await _session(container).scalars(
            sa.insert(FlowAuthoringChats)
            .values(
                tenant_id=user.tenant_id,
                user_id=user.id,
                flow_id=flow_id,
                space_id=access.flow.space_id,
                assistant_id=assistant.id,
                session_id=conversation.id,
                editing=starts_in_edit_mode(access.flow),
            )
            .returning(FlowAuthoringChats)
        )
    ).one()
    default = await _sync_assistant(container, chat)
    await container.audit_service().log_async(
        tenant_id=user.tenant_id,
        actor_id=user.id,
        action=ActionType.FLOW_AUTHORING_CHAT_CREATED,
        entity_type=EntityType.FLOW,
        entity_id=flow_id,
        description="Created a flow authoring chat.",
        metadata=AuditMetadata.standard(
            actor=user,
            target=access.flow,
            extra={
                "assistant_id": str(assistant.id),
                "session_id": str(conversation.id),
            },
        ),
    )
    return _public(chat, default)


async def update_authoring_chat(
    container: Container,
    *,
    flow_id: UUID,
    session_id: UUID,
    editing: bool | None = None,
    expected_revision: int | None = None,
    completion_model_id: UUID | None | NotProvided = NOT_PROVIDED,
    reasoning_effort: str | None | NotProvided = NOT_PROVIDED,
) -> FlowAuthoringChatPublic:
    """Change the chat's edit mode, model or reasoning effort, then bring its
    assistant in line. Entering edit mode after a pause starts a new
    conversation (see ``_idle_since_last_activity``)."""
    chat = await load_authoring_chat(
        container, session_id=session_id, flow_id=flow_id, lock=True
    )
    service = container.flow_service()
    if editing is not None:
        if expected_revision is None:
            raise BadRequestException(
                "Send expected_revision with editing: a mode change is fenced "
                "on the draft revision the caller last read."
            )
        await service.reserve_draft_revision(
            flow_id=flow_id, expected_revision=expected_revision
        )
        if editing:
            await _require_editable_draft(container, chat)
        if chat.editing != editing:
            if editing and await _idle_since_last_activity(container, chat):
                await _start_conversation(container, chat, reason="idle")
            chat.editing = editing
            chat.mode_changed_at = _now()
            await _audit_mode_change(container, chat, reason="requested")
            await _session(container).flush()

    space = await _load_space(container, chat)
    if is_provided(completion_model_id) or is_provided(reasoning_effort):
        await _change_model(
            container,
            chat,
            space,
            completion_model_id=completion_model_id,
            reasoning_effort=reasoning_effort,
        )
    return _public(chat, await _sync_assistant(container, chat, space))


async def _change_model(
    container: Container,
    chat: FlowAuthoringChats,
    space: Space,
    *,
    completion_model_id: UUID | None | NotProvided,
    reasoning_effort: str | None | NotProvided,
) -> None:
    new_model_id = (
        completion_model_id
        if is_provided(completion_model_id)
        else chat.completion_model_id
    )
    new_effort = (
        reasoning_effort if is_provided(reasoning_effort) else chat.reasoning_effort
    )
    if is_provided(completion_model_id) and completion_model_id is not None:
        _require_choosable_model(space, completion_model_id)
    if is_provided(reasoning_effort) and reasoning_effort is not None:
        model = _chat_models(container, space).effective(new_model_id)
        if model is None:
            raise _no_model()
        if _offered_reasoning_effort(model, reasoning_effort) != reasoning_effort:
            raise FlowBadRequestException(
                "The chat's model does not offer this reasoning effort.",
                code=FlowApiErrorCode.AUTHORING_REASONING_EFFORT_UNSUPPORTED,
                context={
                    "reasoning_effort": reasoning_effort,
                    "completion_model_id": str(model.id),
                },
            )
    previous = (chat.completion_model_id, chat.reasoning_effort)
    if previous == (new_model_id, new_effort):
        return
    chat.completion_model_id = new_model_id
    chat.reasoning_effort = new_effort
    user = container.user()
    await container.audit_service().log_async(
        tenant_id=user.tenant_id,
        actor_id=user.id,
        action=ActionType.FLOW_AUTHORING_CHAT_MODEL_CHANGED,
        entity_type=EntityType.FLOW,
        entity_id=chat.flow_id,
        description="Changed the model of a flow authoring chat.",
        metadata=AuditMetadata.standard(
            actor=user,
            target=await container.flow_service().get_flow(chat.flow_id),
            extra={
                "session_id": str(chat.session_id),
                "completion_model_id": (
                    str(new_model_id) if new_model_id is not None else None
                ),
                "reasoning_effort": new_effort,
            },
        ),
    )
    await _session(container).flush()


async def start_authoring_conversation(
    container: Container, *, flow_id: UUID, session_id: UUID
) -> FlowAuthoringChatPublic:
    """Leave the current conversation behind and continue in a new one."""
    chat = await load_authoring_chat(
        container, session_id=session_id, flow_id=flow_id, lock=True
    )
    await require_flow_edit_access(
        scoped_request(chat.space_id), container, flow_id=flow_id
    )
    await _start_conversation(container, chat, reason="requested")
    space = await _load_space(container, chat)
    return _public(chat, _chat_models(container, space).default)
