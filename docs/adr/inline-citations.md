# Inline citations in assistant answers

**Status** Implemented for conversations and public widgets in this change. [Issue #1539](https://github.com/eneo-ai/eneo/issues/1539).

## Why an identical prompt produced different source lists

Eneo asks a model to put a marker beside the words a source supports. A model can follow the instruction literally or put the supported words inside a tag. Both forms contain the same evidence. The previous reader looked for a self-closing tag when selecting sources to save. The words survived, but a wrapped claim could lose its source on reload.

In one local Haiku 4.5 answer, two specialists held six captured sources and the final answer had none. Replaying its fourteen markers against those six records identifies four distinct sources at nine positions. The other five markers all use an unknown alias. This is a reproducible case from development data. Production frequency is unknown.

## Decision and ownership

| Responsibility | Owner |
| --- | --- |
| Read provider markup across arbitrary chunk boundaries, respect Markdown literals and place a wrapped citation after its claim | [InlineCitations](../../backend/src/eneo/assistants/inline_citations.py) |
| Allocate unique prompt aliases, resolve occurrences against known full IDs, order parts and project only visible sources | [AnswerSources and AnswerWriter](../../backend/src/eneo/questions/answer_content.py) |
| Allocate each injected or captured source before giving the model its alias, share reservations within one orchestration | [Assistant](../../backend/src/eneo/assistants/assistant.py) and the existing [tool adapter](../../backend/src/eneo/completion_models/infrastructure/adapters/tenant_model_adapter.py) |
| Commit the answer and ordered parts, including interrupted answers | [QuestionsRepository](../../backend/src/eneo/questions/questions_repo.py) |
| Check session access, project sources visible on this read and attach specialist provenance by exact capture ID | [Question projection](../../backend/src/eneo/questions/question_protocol.py) and the existing [visitor policy](../../backend/src/eneo/widgets/application/visitor_view.py) |
| Encode ordered text and citation occurrences for either streaming protocol | [Conversation projection](../../backend/src/eneo/assistants/api/assistant_protocol.py) and [v3 framing](../../backend/src/eneo/conversations/ui_message_stream.py) |
| Project accepted parts into Markdown, match exact IDs and group passages for first-party displays | [Shared JS client](../../frontend/packages/eneo-js/src/chat/answer-content.js), [citation markers](../../frontend/packages/eneo-js/src/chat/citation-markers.js) and [document grouping](../../frontend/packages/eneo-js/src/chat/reference-documents.js) |

A source has one capture identity, distinct from a document's identity. Two specialists can read different passages of the same document. Their capture IDs keep each passage and author separate. The shared client assigns a document number on its first citation, across both knowledge and tool sources. Inline links and the source list use that number in the primary chat, beta chat and widgets. Each captured passage remains available in the beta source list. A repeated citation is a separate occurrence in the answer and refers to the same entry in its source list. Sources are listed in order of first citation.

The beta activity step passes the captures from its tool calls to the same document grouping, in call order. Each tool call keeps its own arguments and result. The shared grouping keeps explicit sections and PDF pages separate, using page metadata when supplied and the PDF link's page otherwise. The chat previews and the activity step also use the shared page reader to label those readings.

An unknown or ambiguous alias yields ordinary claim text. A stored citation whose full ID is no longer visible also yields just the text. For an answer with stored exact IDs, legacy history preserves the saved marker and checks that its original capture is still visible. Filtering out a competing alias can never create a new link. For older rows without stored parts, resolution uses the records that remain available. Resolving a citation says which record the model cited. It does not evaluate whether the record supports the claim.

## Storage, consumers and rollout

The nullable `questions.answer_parts` column holds ordered text and full-ID citation parts on cited turns, in the same transaction as the legacy answer. Plain text needs only the existing column. Specialist snapshots already own their captured references. History resolves their canonical markers in that snapshot. Existing rows need no backfill. Access checks and widget visibility apply before serialization.

The query parameter, payload examples, SSE negotiation and migration for integrations are specified in the [API guide](../../frontend/apps/docs-site/src/content/docs/api.mdx). The public schema is generated from the Python models. First-party screens request `parts-v1`. Existing HTTP clients choose when to adopt it.

Apply the additive migration before deploying the backend. Deploy support for the option before releasing clients that require it. A structured-only SDK call checks the opening envelope and fails once if the server responds with the older format. Reposting could create a second turn. Revert first-party clients before reverting the backend. The old backend can use the legacy text column with the new nullable column in place. Downgrading the migration drops the saved exact-ID projection, so an ambiguous legacy answer cannot reproduce it afterwards.

The [cross-language fixture](../../backend/tests/fixtures/inline_citations/cases.json) pins ordered occurrences, nested and incomplete tags, lists, literal code and missing sources. Python checks every provider-text split and JS checks every byte split on the negotiated stream. Provider and transport tests cover split tags, old clients, visibility, interruption and source-ID collisions. A [mixed-source fixture](../../frontend/packages/eneo-js/src/endpoints/mixed-citation.fixture.js) checks that the two chats and widgets give a tool result, a knowledge document and the repeated tool result the numbers 1, 2 and 1.
