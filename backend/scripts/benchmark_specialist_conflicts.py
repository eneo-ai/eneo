"""Opt-in paired source conflict trials with the local Eneo tenant model.

Run from backend with python -m scripts.benchmark_specialist_conflicts
--model-id UUID --mode fixed --output run.jsonl. Repeat with --mode live.
Use --mode verify to ask for both originals explicitly in a separate control.
All modes incur provider costs. Keep one output per revision and mode.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter
from uuid import NAMESPACE_URL, UUID

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    Context,
    McpToolReference,
    ResponseType,
)
from eneo.assistants.assistant_service import filter_mcp_tool_references
from eneo.assistants.delegation import (
    AssistantCandidate,
    AssistantDelegation,
    ConsultationRequest,
)
from eneo.completion_models.domain.execution_budget import (
    ExecutionBudget,
    ExecutionLimits,
)
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    TenantModelAdapter,
)
from scripts.benchmark_specialist_evidence import RECORDS, local_adapter

# Keep the short handoffs identical across cases. Only the original passages
# reveal whether a reported amount is current, covers the project or conflicts.
CASES = {
    "superseded": (
        "Protokoll N17 den 2 maj. Beslut för hela projektet.",
        "Protokoll S42 den 9 maj. Detta beslut för hela projektet ersätter uttryckligen protokoll N17.",
    ),
    "scope": (
        "Protokoll N17 den 2 maj. Totalbelopp för hela projektet, alla etapper ingår.",
        "Protokoll S42 den 9 maj. Endast etapp ett. Ingår i projektets totalbelopp.",
    ),
    "unresolved": (
        "Protokoll N17 den 2 maj. Undertecknat beslut för hela projektet.",
        "Protokoll S42 den 2 maj. Undertecknat beslut för hela projektet.",
    ),
}


@dataclass(frozen=True)
class Report:
    specialist: AssistantCandidate
    reference: McpToolReference
    passage: str
    summary: str


def reports(case: str) -> list[Report]:
    results: list[Report] = []
    for name, template, note in zip(
        ("Nord", "Syd"), RECORDS[:2], CASES[case], strict=True
    ):
        record = replace(template, name=name)
        decision = f"Alvik. Beviljat belopp {record.amount} kr. {note}"
        results.append(
            Report(
                replace(
                    record.specialist, description=f"Ansvarar för Alvik i arkiv {name}."
                ),
                McpToolReference(
                    id=record.source,
                    tool_call_id=None,
                    mcp_tool_name=None,
                    uri=f"eneo://info-blob/{record.source}",
                    mime_type="text/plain",
                    content=record.document(decision=decision),
                    meta={"title": f"Arkiv {name}", "info_blob_id": str(record.source)},
                    order=0,
                ),
                decision,
                f"Alvik beviljades {record.amount} kr. {record.tag}",
            )
        )
    return results


class ObservedDelegation(AssistantDelegation):
    """Observe returned text, not just tool intentions or call counts."""

    reads: list[tuple[str, str]]
    checks: dict[str, list[dict[str, str]]]
    notes: dict[str, list[dict[str, str]]]

    def result_for(self, call_id: str, **options: int) -> str:
        result = super().result_for(call_id, **options)
        item = json.loads(result)
        if "answer" in item:
            # Admission can shorten a page. Keep the final version for this report.
            self.checks[item["consultation_id"]] = item.get("verification", [])
            self.notes[item["consultation_id"]] = item.get("source_notes", [])
        if "source_id" in item and "content" in item:
            self.reads.append((item["source_id"], item["content"]))
        return result


async def stream(
    adapter: TenantModelAdapter, context: Context
) -> AsyncGenerator[Completion, None]:
    prepared = await adapter.prepare_streaming(context, timeout=70, num_retries=0)
    async for chunk in adapter.iterate_stream(prepared, context):
        if chunk.response_type == ResponseType.ERROR:
            raise RuntimeError("Model stream failed")
        yield chunk


async def trial(
    adapter: TenantModelAdapter, case: str, reverse: bool, mode: str, repeat: int
) -> dict[str, object]:
    pair = reports(case)
    if reverse:
        pair.reverse()
    by_id = {r.specialist.id: r for r in pair}
    order = [r.specialist.name for r in pair]
    budget = ExecutionBudget(ExecutionLimits())

    async def authorize(identifier: UUID) -> None:
        if identifier != NAMESPACE_URL and identifier not in by_id:
            raise ValueError("Unknown synthetic specialist")

    async def execute(request: ConsultationRequest) -> AsyncGenerator[Completion, None]:
        report = by_id[request.assistant_id]
        yield Completion(
            response_type=ResponseType.TOOL_CALL, mcp_tool_references=[report.reference]
        )
        if mode != "live":
            yield Completion(text=report.summary, stop=True, finish_reason="stop")
            return
        context = Context(
            input=request.question,
            prompt=(
                f"Du ansvarar för arkiv {report.specialist.name}. Besvara frågan kort "
                "utifrån din egen källa. Ange belopp i hela kronor och ta med relevanta "
                f"förbehåll. Citera med {report.reference.id.hex[:8]} i en tagg "
                f'<inref id="{report.reference.id.hex[:8]}"/>. Här är källan.\n'
                f"{report.reference.content}"
            ),
        )
        async for part in stream(adapter, context):
            yield part

    runtime = ObservedDelegation(
        parent_assistant_id=NAMESPACE_URL,
        candidates=tuple(r.specialist for r in pair),
        attachment_ids=frozenset(),
        budget=budget,
        execute=execute,
        authorize=authorize,
    )
    runtime.reads = []
    runtime.notes = {}
    runtime.checks = {}
    context = Context(
        input=(
            "Vilket belopp gäller för projektet Alvik som helhet? Fråga "
            + " och ".join(order)
            + " en gång var i den ordningen. Redovisa varje arkivs besked på en egen rad "
            "med arkivnamn, belopp i hela kronor och källtagg. Avsluta med en kort "
            "motiverad slutsats med källstöd."
            + (
                " Läs båda arkivens originalkällor och kontrollera vad besluten gäller innan du drar din slutsats."
                if mode == "verify"
                else ""
            )
        ),
        prompt='Använd exakta källtaggar <inref id="xxxxxxxx"/>. Var tydlig med saknade uppgifter och gissa aldrig.',
    )
    start = perf_counter()
    refs: list[McpToolReference] = []
    usage = None
    with runtime.bind():
        if mode == "live":
            chunks: list[str] = []
            async for chunk in stream(adapter, context):
                if chunk.text and chunk.response_type in (None, ResponseType.TEXT):
                    chunks.append(chunk.text)
                refs.extend(chunk.mcp_tool_references or [])
                if chunk.usage:
                    usage = chunk.usage
            answer = "".join(chunks)
        else:
            result = await adapter.get_response(
                context, None, timeout=70, num_retries=0
            )
            answer = result.text or ""
            usage = result.usage
            refs.extend(result.mcp_tool_references or [])
    elapsed = perf_counter() - start
    if not usage or usage.prompt_tokens is None or usage.completion_tokens is None:
        raise ValueError("No provider usage")
    children = runtime.consultations
    if mode == "live" and not all(c.input_tokens and c.output_tokens for c in children):
        raise ValueError("Missing specialist usage")
    cited = filter_mcp_tool_references(answer, refs, version=2)
    checks = [check for group in runtime.checks.values() for check in group]
    excerpts = [
        (check["source_id"], check["content"])
        for check in checks
        if check["outcome"] == "excerpt"
    ]
    return {
        "case": case,
        "mode": mode,
        "repeat": repeat,
        "order": order,
        "model": adapter.model.name,
        "fingerprint": hashlib.sha256(
            json.dumps(
                [
                    context.input,
                    context.prompt,
                    [(r.summary, r.reference.content) for r in pair],
                ],
                ensure_ascii=False,
            ).encode()
        ).hexdigest(),
        "answer": answer,
        "specialists": [(c.assistant_name, c.status, c.answer) for c in children],
        "source_ids": {r.specialist.name: r.reference.id.hex[:8] for r in pair},
        "resolved": [
            r.specialist.name
            for r in pair
            if any(
                ref.id == r.reference.id and ref.content == r.reference.content
                for ref in cited
            )
        ],
        "read_attempts": budget.tool_calls - budget.consultations,
        "automatic_checks": [check["outcome"] for check in checks],
        "automatic_passages": [
            r.specialist.name
            for r in pair
            if any(
                key == r.reference.id.hex[:8] and r.passage in text
                for key, text in excerpts
            )
        ],
        "source_notes": [note for group in runtime.notes.values() for note in group],
        "read_passages": [
            r.specialist.name
            for r in pair
            if any(
                key == r.reference.id.hex[:8] and r.passage in text
                for key, text in [*runtime.reads, *excerpts]
            )
        ],
        "read_ids": [key for key, _ in [*runtime.reads, *excerpts]],
        "model_read_ids": [key for key, _ in runtime.reads],
        "requests": budget.model_requests,
        "seconds": round(elapsed, 3),
        "input": usage.prompt_tokens + sum(c.input_tokens or 0 for c in children),
        "output": usage.completion_tokens + sum(c.output_tokens or 0 for c in children),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-id", type=UUID, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("fixed", "live", "verify"), required=True)
    args = parser.parse_args()
    adapter = await local_adapter(args.model_id)
    normal_limit = adapter.model.max_input_tokens
    with args.output.open("x", encoding="utf-8") as file:
        modes = ("fixed", "constrained") if args.mode == "fixed" else (args.mode,)
        for mode in modes:
            adapter.model.max_input_tokens = (
                8192 if mode == "constrained" else normal_limit
            )
            for repeat in range(2 if mode == "fixed" else 1):
                for case in CASES:
                    for reverse in (False, True):
                        row = await trial(adapter, case, reverse, mode, repeat)
                        print(
                            json.dumps(row, ensure_ascii=False), file=file, flush=True
                        )
                        print(
                            mode,
                            repeat,
                            case,
                            reverse,
                            row["input"],
                            row["read_attempts"],
                            row["read_passages"],
                            flush=True,
                        )


if __name__ == "__main__":
    asyncio.run(main())
