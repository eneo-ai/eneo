from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import pytest

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    McpToolReference,
    ToolCallMetadata,
)
from eneo.assistants.api.assistant_router import get_specialist_instructions
from eneo.assistants.delegation import (
    CONSULT_ASSISTANT_TOOL,
    READ_SPECIALIST_SOURCE_TOOL,
    AssistantCandidate,
    AssistantDelegation,
    ConsultationRequest,
)
from eneo.assistants.specialist_evidence import SPECIALIST_INSTRUCTION
from eneo.completion_models.domain.execution_budget import (
    ExecutionBudget,
    ExecutionLimits,
)
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    _ToolResultBudget,
)
from eneo.main.exceptions import UnauthorizedException


def reference(
    prefix: str, content: str, mime_type: str = "text/plain"
) -> McpToolReference:
    return McpToolReference(
        id=UUID(hex=prefix + uuid4().hex[8:]),
        tool_call_id=None,
        mcp_tool_name=None,
        uri="eneo://synthetic/private-address",
        mime_type=mime_type,
        content=content,
        meta={"title": "Private MCP metadata"},
        order=0,
    )


class Scenario:
    def __init__(self, tool_limit: int = 48):
        self.parent = uuid4()
        self.child = uuid4()
        self.other = uuid4()
        self.revoked: set[UUID] = set()
        self.refs = [reference("a1234567", "Full text of the first decision.")]
        self.reply = 'Approved. <inref id="a1234567"/>'
        self.runtime = AssistantDelegation(
            parent_assistant_id=self.parent,
            candidates=(
                AssistantCandidate(self.child, "Reviewer", "Review documents"),
                AssistantCandidate(self.other, "Auditor", "Audit records"),
            ),
            attachment_ids=frozenset(),
            budget=ExecutionBudget(ExecutionLimits(tool_calls=tool_limit)),
            execute=self.execute,
            authorize=self.authorize,
        )

    async def authorize(self, assistant_id: UUID) -> frozenset[UUID]:
        if assistant_id in self.revoked:
            raise UnauthorizedException()
        return frozenset({self.child, self.other} - self.revoked)

    async def execute(
        self, request: ConsultationRequest
    ) -> AsyncGenerator[Completion, None]:
        yield Completion(
            text=self.reply,
            mcp_tool_references=self.refs,
            tool_calls_metadata=[
                ToolCallMetadata(
                    server_name="knowledge",
                    tool_name="retrieve",
                    upload_free_reference_ids=tuple(r.id for r in self.refs),
                )
            ],
        )

    async def call(self, tool: str, **fields: object) -> str:
        # A provider is allowed to reuse a tool call ID in a later round.
        async for _ in self.runtime.call(
            call_id="same", name=tool, arguments=json.dumps(fields)
        ):
            pass
        return self.runtime.result_for("same")

    async def consult(self, assistant_id: UUID | None = None) -> str:
        return await self.call(
            CONSULT_ASSISTANT_TOOL,
            assistant_id=str(assistant_id or self.child),
            question="Review?",
        )

    async def read(self, **overrides: object) -> str:
        fields: dict[str, object] = {
            "consultation_id": str(self.runtime.consultations[-1].id),
            "source_id": "a1234567",
            "query": "",
            "offset": 0,
        }
        fields.update(overrides)
        result = await self.call(READ_SPECIALIST_SOURCE_TOOL, **fields)
        assert not self.runtime.references_for("same")
        return result


async def test_editor_shows_only_the_fixed_instructions_used_during_consultation():
    scene = Scenario()
    instructions = await get_specialist_instructions()
    consult, read = scene.runtime.tool_definitions

    fixed, candidates = consult.description.split(" Candidates: ", 1)
    assert json.loads(candidates)[0]["id"] == str(scene.child)
    assert instructions.model_dump() == {
        "consultation": fixed,
        "source_reading": read.description,
        "specialist": SPECIALIST_INSTRUCTION,
    }

    scene.runtime.unavailable_candidates = 1
    assert scene.runtime.tool_definition.description.startswith(
        instructions.consultation + " 1 configured specialist(s)"
    )
    assert "Reviewer" not in instructions.model_dump_json()


async def test_two_specialists_trigger_original_checks_without_a_model_read():
    scene = Scenario()
    filler = "Unrelated archive text. " * 1200
    original = "QZ-15 covers every region. Limit 517230 units."
    scope = "Only the northern office. Part of the regional total. Limit 321515."
    scene.reply = 'Limit 517 230. <inref id="a1234567"/>'
    scene.refs = [reference("a1234567", filler + original + filler)]
    first = json.loads(await scene.consult())
    assert "verification" not in first
    scene.reply = 'Limit 321515. <inref id="b1234567"/>'
    scene.refs = [reference("b1234567", filler + scope + filler)]
    second = json.loads(await scene.consult(scene.other))
    left, right = second["verification"]
    assert left["consultation_id"] == first["consultation_id"]
    assert left["source_id"] == "a1234567"
    assert original in left["content"]
    assert right["consultation_id"] == second["consultation_id"]
    assert right["source_id"] == "b1234567"
    assert scope in right["content"]
    assert scene.runtime.budget.consultations == 2
    assert scene.runtime.budget.tool_calls == 4
    assert len(scene.runtime.result_for("same")) < 2000
    small = json.loads(scene.runtime.result_for("same", characters=256))
    assert small["verification"] == [{"outcome": "insufficient_budget"}]
    assert small["answer"] == scene.reply
    assert scene.runtime.budget.tool_calls == 4


async def test_automatic_checks_skip_uncited_text_and_leave_other_citations_readable():
    scene = Scenario()
    scene.reply = "The files do not establish which decision applies."
    first = json.loads(await scene.consult())
    keys = ["b0000001", "b0000002", "b0000003", "b0000004"]
    scene.refs = [reference(key, f"Original for {key}") for key in keys]
    scene.reply = "Approved. " + " ".join(f'<inref id="{key}"/>' for key in keys)
    second = json.loads(await scene.consult(scene.other))
    checks = second["verification"]
    assert checks[0] == {
        "consultation_id": first["consultation_id"],
        "outcome": "no_cited_text",
    }
    assert [check["source_id"] for check in checks[1:-1]] == keys[:3]
    assert checks[-1]["outcome"] == "more_sources"
    assert scene.runtime.budget.tool_calls == 5
    assert "Original for b0000004" in await scene.read(source_id=keys[3])


async def test_followups_only_check_each_report_once_after_a_second_specialist_replies():
    scene = Scenario()
    first = json.loads(await scene.consult())
    scene.reply = 'Clarification. <inref id="b1234567"/>'
    scene.refs = [reference("b1234567", "Clarification from the first specialist.")]
    second = json.loads(await scene.consult())
    assert "verification" not in second
    scene.reply = 'Update. <inref id="c1234567"/>'
    scene.refs = [reference("c1234567", "A later decision.")]
    third = json.loads(await scene.consult(scene.other))
    assert [item["consultation_id"] for item in third["verification"]] == [
        item["consultation_id"] for item in (first, second, third)
    ]
    scene.reply = 'Applies from May. <inref id="d1234567"/>'
    scene.refs = [reference("d1234567", "This decision applies from May.")]
    fourth = json.loads(await scene.consult())
    assert [item["source_id"] for item in fourth["verification"]] == ["d1234567"]
    assert scene.runtime.budget.tool_calls == 8


async def test_rekeyed_citation_finds_the_decision_when_the_amount_is_repeated():
    scene = Scenario()
    await scene.consult()
    decision = "QZ-47 grants 517230 units from 1 May except for the islands."
    previous = "Draft. 517230 units were proposed."
    scene.refs = [reference("a1234567", previous + " unrelated " * 300 + decision)]
    scene.reply = '517 230 units under QZ-47. <inref id="a1234567"/>'
    result = json.loads(await scene.consult(scene.other))
    new_key = result["sources"][0]["source_id"]
    assert new_key != "a1234567"
    excerpt = result["verification"][1]
    assert excerpt["source_id"] == new_key
    assert decision in excerpt["content"]
    assert previous not in excerpt["content"]
    answer = scene.reply.replace("a1234567", new_key)
    assert scene.runtime.consultations[-1].answer == result["answer"] == answer
    assert json.loads(await scene.read(source_id="answer"))["content"] == answer


async def test_automatic_excerpt_does_not_prevent_reading_a_distant_correction():
    scene = Scenario()
    await scene.consult()
    decision = "Signed decision. Grant of 329141 units."
    correction = "Correction. This decision was withdrawn from 10 June."
    scene.refs = [reference("b1234567", decision + " unrelated " * 300 + correction)]
    scene.reply = 'Grant of 329141 units. <inref id="b1234567"/>'
    result = json.loads(await scene.consult(scene.other))
    excerpt = result["verification"][1]
    assert decision in excerpt["content"]
    assert correction not in excerpt["content"]
    update = json.loads(await scene.read(source_id="b1234567", query="Correction"))
    assert correction in update["content"]
    assert update["source_id"] == excerpt["source_id"]
    assert update["consultation_id"] == excerpt["consultation_id"]
    assert scene.runtime.budget.consultations == 2


async def test_rechecking_a_revoked_first_specialist_withholds_its_excerpt():
    scene = Scenario()
    await scene.consult()
    scene.revoked.add(scene.child)
    scene.refs = [reference("b1234567", "Second source.")]
    scene.reply = 'Pending. <inref id="b1234567"/>'
    result = await scene.consult(scene.other)
    assert "Full text of the first decision" not in result
    first, second = json.loads(result)["verification"]
    assert first["outcome"] == "denied"
    assert second["content"] == "Second source."


async def test_verification_does_not_guess_at_an_ambiguous_match_or_exceed_the_budget():
    scene = Scenario(tool_limit=3)
    scene.refs = [reference("a1234567", "Repeated value 345678. " * 300)]
    scene.reply = 'Repeated value 345678. <inref id="a1234567"/>'
    await scene.consult()
    scene.refs = [reference("b1234567", "Private second passage.")]
    scene.reply = 'Different. <inref id="b1234567"/>'
    result = await scene.consult(scene.other)
    assert "Private second passage" not in result
    first, second = json.loads(result)["verification"]
    assert first["outcome"] == "no_unique_match"
    assert second["outcome"] == "execution_limit_reached"
    assert scene.runtime.budget.tool_calls == 3


@pytest.mark.parametrize("available_checks", [0, 1])
async def test_budget_exhaustion_marks_every_unchecked_report(available_checks: int):
    scene = Scenario(tool_limit=3 + available_checks)
    scene.refs.append(reference("a2345678", "Additional material."))
    scene.reply += ' More detail. <inref id="a2345678"/>'
    first = json.loads(await scene.consult())
    scene.reply = 'Clarification. <inref id="b1234567"/>'
    scene.refs = [reference("b1234567", "Clarifying material.")]
    second = json.loads(await scene.consult())
    scene.reply = 'Update. <inref id="c1234567"/>'
    scene.refs = [reference("c1234567", "Updated material.")]
    third = json.loads(await scene.consult(scene.other))

    checks = third["verification"]
    if available_checks:
        assert checks[0]["outcome"] == "excerpt"
        assert checks[0]["source_id"] == "a1234567"
    assert checks[available_checks:] == [
        {
            "consultation_id": report["consultation_id"],
            "outcome": "execution_limit_reached",
        }
        for report in (first, second, third)
    ]
    assert third["answer"] == scene.reply
    assert scene.runtime.budget.tool_calls == 3 + available_checks


async def test_two_consultations_of_one_blob_link_to_the_right_excerpt():
    scene = Scenario()
    first = json.loads(await scene.consult())
    first_id = first["consultation_id"]
    assert first["sources"][0]["source_id"] == "a1234567"
    scene.refs = [reference("a1234567", "A different chunk of that document.")]
    second = json.loads(await scene.consult())
    second_prefix = second["sources"][0]["source_id"]
    assert second_prefix != "a1234567"
    assert second["answer"] == f'Approved. <inref id="{second_prefix}"/>'
    saved = scene.runtime.consultations[1]
    assert saved.references[0].id.hex[:8] == second_prefix
    assert saved.tool_calls[0].upload_free_reference_ids == (saved.references[0].id,)
    assert saved.references == scene.runtime.references_for("same")
    assert "first decision" in await scene.read(consultation_id=first_id)
    assert "different chunk" in await scene.read(source_id=second_prefix)
    assert json.loads(await scene.read())["outcome"] == "unavailable"
    assert (
        json.loads(await scene.read(consultation_id=first_id, source_id=second_prefix))[
            "outcome"
        ]
        == "unavailable"
    )


async def test_ambiguous_invented_and_display_only_sources_cannot_support_a_claim():
    scene = Scenario()
    scene.reply += ' <inref id="deadbeef"/> <inref id="10000000"/>'
    scene.refs.extend(
        [
            reference("a1234567", "Ambiguous"),
            reference("10000000", "Picture", "image/png"),
        ]
    )
    result = json.loads(await scene.consult())
    assert result["sources"] == []
    assert "<inref" not in result["answer"]
    assert "source unavailable" in result["answer"]
    assert scene.runtime.references_for("same") == [scene.refs[2]]
    for source_id in ("10000000", "deadbeef", "a1234567"):
        assert (
            json.loads(await scene.read(source_id=source_id))["outcome"]
            == "unavailable"
        )


@pytest.mark.parametrize("role", ["parent", "specialist"])
async def test_revoking_either_assistant_blocks_a_later_read(role: str):
    scene = Scenario()
    await scene.consult()
    scene.revoked.add(scene.child if role == "specialist" else scene.parent)
    assert json.loads(await scene.read()) == {"outcome": "denied"}
    assert json.loads(await scene.read(source_id="answer")) == {"outcome": "denied"}


async def test_reads_cannot_escape_the_turn_or_fetch_a_url():
    scene = Scenario()
    handoff = await scene.consult()
    assert "private-address" not in handoff and "Private MCP" not in handoff
    other = Scenario()
    await other.consult()
    foreign_id = str(other.runtime.consultations[0].id)
    assert (
        json.loads(await scene.read(consultation_id=foreign_id))["outcome"]
        == "unavailable"
    )
    for fields in (
        {"offset": -1},
        {"offset": True},
        {"query": "x" * 161},
        {"source_id": "https://example.com"},
        {"uri": "file:///test"},
    ):
        assert json.loads(await scene.read(**fields))["outcome"] == "denied"
    assert json.loads(await scene.read(query=".*"))["outcome"] == "no_match"
    assert json.loads(await scene.read(offset=50_000))["outcome"] == "unavailable"


async def test_source_paging_and_answer_continuation_use_one_tool_budget():
    scene = Scenario(tool_limit=4)
    scene.refs = [reference("a1234567", "Å" * 2500 + "end")]
    scene.reply = "A" * 7995 + '<inref id="a1234567"/> Additional detail'
    first = json.loads(await scene.consult())
    assert "<inref" not in first["answer"]
    rest = json.loads(await scene.read(source_id="answer", offset=first["next_offset"]))
    assert first["answer"] + rest["content"] == scene.reply
    page = json.loads(await scene.read())
    more = json.loads(await scene.read(offset=page["next_offset"]))
    assert page["content"] + more["content"] == scene.refs[0].content
    assert json.loads(await scene.read())["reason"] == "execution_limit_reached"
    assert scene.runtime.budget.consultations == 1
    assert scene.runtime.budget.tool_calls == 4


async def test_cited_source_precedes_unrelated_sources_and_stays_readable():
    scene = Scenario()
    scene.refs = [reference(f"f00000{i:02x}", f"Entry {i}") for i in range(25)]
    scene.reply = 'See the final decision. <inref id="f0000018"/>'
    result = json.loads(await scene.consult())
    assert result["sources"][0]["source_id"] == "f0000018"
    assert result["omitted_sources"] + len(result["sources"]) == 25
    assert len(scene.runtime.consultations[0].references) == 25
    assert json.loads(await scene.read(source_id="f0000018"))["content"] == "Entry 24"


async def test_parent_source_id_is_not_reused_by_a_specialist():
    scene = Scenario()
    scene.runtime.budget.reference_prefixes.add("a1234567")
    result = json.loads(await scene.consult())
    prefix = result["sources"][0]["source_id"]
    assert prefix != "a1234567"
    assert result["answer"] == f'Approved. <inref id="{prefix}"/>'
    assert json.loads(await scene.read())["outcome"] == "unavailable"
    assert "first decision" in await scene.read(source_id=prefix)


async def test_no_read_after_an_unauthorized_consultation():
    scene = Scenario()
    scene.revoked.add(scene.parent)
    assert json.loads(await scene.consult()) == {"outcome": "denied"}
    scene.revoked.clear()
    assert json.loads(await scene.read()) == {"outcome": "unavailable"}
    assert json.loads(await scene.read(source_id="answer")) == {
        "outcome": "unavailable"
    }


async def test_one_long_reply_leaves_room_for_five_short_replies():
    scene = Scenario()
    budget = _ToolResultBudget(token_limit=8192, litellm_model="openai/gpt-4o")
    for index in range(6):
        scene.refs = [reference(f"f000000{index}", "Details " * 25_000)]
        claim = f'Claim {index}. <inref id="f000000{index}"/>'
        scene.reply = claim + (" 🦊" * 7_000 if index == 0 else "")
        await scene.consult()
        result = json.loads(budget.admit_specialist(scene.runtime, "same"))
        assert result["answer"].startswith(claim)
        assert result["sources"][0]["source_id"] == f"f000000{index}"
        assert ("next_offset" in result) == (index == 0)
        assert scene.runtime.consultations[-1].answer == scene.reply
