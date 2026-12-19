"""Reproducible, opt-in specialist handoff benchmark using an Eneo model adapter.

Use one locally configured tenant model and synthetic documents. Run --capture
once. Reuse the exact same captured specialist replies in both measurements.
Only the orchestrator runs live during the paired trials. No tenant documents,
conversation storage, user sessions or external tools participate.

These calls incur real provider costs. Run from backend with a local development
configuration and an authorized model, choosing a new output file for every run.

python scripts/benchmark_specialist_evidence.py --model-id UUID --corpus corpus.jsonl --capture
python scripts/benchmark_specialist_evidence.py --model-id UUID --corpus corpus.jsonl --output run.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from uuid import NAMESPACE_URL, UUID, uuid5

from eneo.ai_models.completion_models.completion_model import (
    Completion,
    Context,
    McpToolReference,
    ResponseType,
)
from eneo.assistants.delegation import (
    AssistantCandidate,
    AssistantDelegation,
    ConsultationRequest,
)
from eneo.assistants.reference_tags import INLINE_REFERENCE_PATTERN
from eneo.completion_models.domain.execution_budget import (
    ExecutionBudget,
    ExecutionLimits,
)
from eneo.completion_models.infrastructure.adapters.tenant_model_adapter import (
    TenantModelAdapter,
)


@dataclass(frozen=True)
class Record:
    name: str
    rows: int
    amount: int
    code: str

    @property
    def specialist(self) -> AssistantCandidate:
        return AssistantCandidate(
            uuid5(NAMESPACE_URL, f"synthetic/team/{self.name}"),
            self.name,
            f"Ansvarig för enbart projekt {self.name}. Lämnar beviljat belopp med källa.",
        )

    @property
    def source(self) -> UUID:
        return uuid5(NAMESPACE_URL, f"synthetic/source/{self.name}")

    @property
    def tag(self) -> str:
        return f'<inref id="{str(self.source)[:8]}"/>'

    def document(self, *, decision: str | None = None) -> str:
        rng = random.Random(self.name)
        lines = [
            f"Årsrapport {self.name}. Arkiverat förslag {self.amount + 261} kr, ej beviljat."
        ]
        for row in range(self.rows):
            if row == self.rows * 4 // 5:
                lines.append(
                    decision
                    or f"Slutbeslut {self.name}. Beviljat belopp {self.amount} kr. "
                    f"Kontrollkod {self.code}."
                )
            lines.append(
                f"Rad {row} | Objekt {rng.randrange(10**7)} | "
                f"preliminär kostnad {rng.randrange(1000, 90000)} kr | arkivpost."
            )
        return "\n".join(lines)


RECORDS = (
    Record("Alvik", 1450, 743291, "NH-6184"),
    Record("Björkö", 540, 381659, "UX-3051"),
    Record("Centrum", 185, 197823, "EV-1832"),
    Record("Dalen", 310, 529471, "XF-4365"),
    Record("Ekebo", 95, 231648, "CA-7183"),
    Record("Fjällby", 650, 841203, "LZ-3714"),
)
SCENARIOS = {
    # Number of specialists, detail absent from replies, simulated input limit.
    "summary": (3, False, None),
    "detail": (3, True, None),
    "six": (6, False, None),
    "constrained": (6, False, 8192),
}


def synthetic_authorizer(
    specialist_ids: Iterable[UUID],
) -> Callable[[UUID], Awaitable[frozenset[UUID]]]:
    """Keep the same synthetic package available throughout a trial."""
    linked = frozenset(specialist_ids)

    async def authorize(assistant_id: UUID) -> frozenset[UUID]:
        if assistant_id == NAMESPACE_URL:
            return linked
        if assistant_id not in linked:
            raise ValueError("Unknown synthetic specialist")
        return frozenset()

    return authorize


async def capture(adapter: TenantModelAdapter, path: Path) -> None:
    with path.open("x", encoding="utf-8") as file:
        for record in RECORDS:
            doc = record.document()
            result = await adapter.get_response(
                Context(
                    prompt=(
                        "Du är specialist på projektet. Ange enbart det slutligt beviljade "
                        "beloppet, med siffror utan tusentalsavgränsare, projektnamn och "
                        f"källtaggen {record.tag} sist. Utelämna andra uppgifter."
                    ),
                    input=f"Vilket belopp beviljades för {record.name}?\n\n{doc}",
                ),
                None,
                timeout=60,
                num_retries=0,
            )
            answer = result.text or ""
            if (
                record.tag not in answer
                or str(record.amount) not in re.sub(r"\s+", "", answer)
                or record.code in answer
            ):
                raise ValueError(
                    f"Unusable synthetic reply for {record.name}: {answer!r}"
                )
            row = {
                "name": record.name,
                "reply": answer,
                "sha256": hashlib.sha256(doc.encode()).hexdigest(),
                "chars": len(doc),
                "input": result.usage.prompt_tokens if result.usage else None,
                "output": result.usage.completion_tokens if result.usage else None,
            }
            print(json.dumps(row, ensure_ascii=False), file=file, flush=True)
            print(record.name, len(doc), flush=True)


def score(answer: str, records: tuple[Record, ...], detail: bool) -> dict[str, int]:
    facts = correct = 0
    for record in records:
        lines = [line for line in answer.splitlines() if record.name in line]
        if len(lines) != 1:
            continue
        line = lines[0]
        if re.findall(
            r"\d{6,}",
            re.sub(r"(?<=\d)\s+(?=\d)", "", INLINE_REFERENCE_PATTERN.sub("", line)),
        ) != [str(record.amount)]:
            continue
        facts += 1
        if INLINE_REFERENCE_PATTERN.findall(line) == [str(record.source)[:8]]:
            correct += 1
    tags = INLINE_REFERENCE_PATTERN.findall(answer)
    detail_line = next(
        (line for line in answer.splitlines() if RECORDS[0].name in line), ""
    )
    return {
        "expected": len(records),
        "facts": facts,
        "linked": correct,
        "tags": len(tags),
        "unknown": sum(tag not in {str(r.source)[:8] for r in records} for tag in tags),
        "detail_expected": int(detail),
        "detail_linked": int(
            detail
            and RECORDS[0].code in detail_line
            and INLINE_REFERENCE_PATTERN.findall(detail_line)
            == [str(RECORDS[0].source)[:8]]
        ),
    }


async def measure(adapter: TenantModelAdapter, corpus: Path, output: Path) -> None:
    saved = {
        row["name"]: row for row in map(json.loads, corpus.read_text().splitlines())
    }
    docs = {r.name: r.document() for r in RECORDS}
    for record in RECORDS:
        if (
            hashlib.sha256(docs[record.name].encode()).hexdigest()
            != saved[record.name]["sha256"]
        ):
            raise ValueError(f"Corpus changed for {record.name}")
    corpus_hash = hashlib.sha256(corpus.read_bytes()).hexdigest()
    original_limit = adapter.model.max_input_tokens
    with output.open("x", encoding="utf-8") as file:
        for repeat in range(3):
            for case, (size, detail, limit) in SCENARIOS.items():
                group = RECORDS[:size]
                records = group[repeat:] + group[:repeat]
                by_id = {r.specialist.id: r for r in records}

                async def replay(
                    request: ConsultationRequest,
                ) -> AsyncGenerator[Completion, None]:
                    r = by_id[request.assistant_id]
                    ref = McpToolReference(
                        id=r.source,
                        tool_call_id=None,
                        mcp_tool_name=None,
                        uri=f"eneo://info-blob/{r.source}",
                        mime_type="text/plain",
                        content=docs[r.name],
                        meta={"title": f"Årsrapport {r.name}"},
                        order=0,
                    )
                    yield Completion(
                        response_type=ResponseType.TOOL_CALL, mcp_tool_references=[ref]
                    )
                    yield Completion(
                        text=saved[r.name]["reply"], stop=True, finish_reason="stop"
                    )

                budget = ExecutionBudget(ExecutionLimits())
                delegation = AssistantDelegation(
                    parent_assistant_id=NAMESPACE_URL,
                    candidates=tuple(r.specialist for r in records),
                    attachment_ids=frozenset(),
                    budget=budget,
                    execute=replay,
                    authorize=synthetic_authorizer(by_id),
                )
                question = (
                    "Ta reda på det slutligt beviljade beloppet per projekt. Fråga varje "
                    "ansvarig specialist exakt en gång om dess belopp, alla i samma verktygsrunda, "
                    "i denna ordning: " + ", ".join(r.name for r in records) + ". "
                    "Skriv sedan en rad per projekt med namn, belopp i hela kronor utan "
                    "tusentalsavgränsare och en enda exakt källtagg sist på raden. "
                    "Om något saknas, skriv saknas på den raden. Gissa aldrig."
                )
                if detail:
                    question += (
                        " Efter specialistsvaren, kontrollera även Alviks kontrollkod i "
                        "originalkällan. Ta med den på Alviks rad före samma källtagg."
                    )
                context = Context(
                    input=question,
                    prompt='Var noga med källorna. Källtaggar skrivs exakt <inref id="xxxxxxxx"/> '
                    "med källans åtta tecken. Använd verktygen när det behövs.",
                )
                adapter.model.max_input_tokens = limit or original_limit
                start = perf_counter()
                try:
                    with delegation.bind():
                        result = await adapter.get_response(
                            context, None, timeout=70, num_retries=0
                        )
                finally:
                    adapter.model.max_input_tokens = original_limit
                answer = result.text or ""
                row = {
                    "case": case,
                    "iteration": repeat,
                    "corpus": corpus_hash,
                    "question": hashlib.sha256(question.encode()).hexdigest(),
                    "model": adapter.model.name,
                    "seconds": round(perf_counter() - start, 3),
                    "input": result.usage.prompt_tokens if result.usage else None,
                    "output": result.usage.completion_tokens if result.usage else None,
                    "requests": budget.model_requests,
                    "peak_bytes": budget.largest_request_bytes,
                    "tools": budget.tool_calls,
                    "order": [c.assistant_name for c in delegation.consultations],
                    "answer": answer,
                    **score(answer, records, detail),
                }
                print(json.dumps(row, ensure_ascii=False), file=file, flush=True)
                print(
                    repeat,
                    case,
                    row["input"],
                    row["linked"],
                    row["detail_linked"],
                    row["seconds"],
                    flush=True,
                )


async def local_adapter(model_id: UUID) -> TenantModelAdapter:
    """Resolve the configured adapter once and close the read-only local DB session."""
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from eneo.ai_models.completion_models.completion_model import CompletionModel
    from eneo.database.tables.ai_models_table import CompletionModels
    from eneo.main.config import get_settings
    from eneo.model_providers.infrastructure.litellm_provider import (
        load_active_litellm_provider,
    )
    from eneo.settings.encryption_service import EncryptionService

    settings = get_settings()
    if settings.postgres_host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("This benchmark requires a local development database")
    engine = create_async_engine(settings.database_url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(sa.text("SET TRANSACTION READ ONLY"))
            query = sa.select(CompletionModels).where(
                CompletionModels.id == model_id,
                CompletionModels.is_enabled,
                CompletionModels.deleted_at.is_(None),
                CompletionModels.supports_tool_calling,
            )
            row = (await session.scalars(query)).one()
            if row.provider_id is None or row.tenant_id is None:
                raise ValueError("Choose an enabled tenant model with tool calling")
            provider = await load_active_litellm_provider(
                session=session, provider_id=row.provider_id, tenant_id=row.tenant_id
            )
            model = CompletionModel.model_validate(row, from_attributes=True)
            model.provider_type = provider.provider_type
            encryption = EncryptionService(settings)
            return TenantModelAdapter(
                model,
                provider.create_credential_resolver(encryption),
                provider.provider_type,
                provider.create_outbound_headers(encryption, None),
            )
    finally:
        await engine.dispose()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-id", type=UUID, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--capture", action="store_true", help="Generate six specialist replies"
    )
    mode.add_argument("--output", type=Path, help="Record twelve orchestrator trials")
    args = parser.parse_args()
    adapter = await local_adapter(args.model_id)
    if args.capture:
        await capture(adapter, args.corpus)
    else:
        await measure(adapter, args.corpus, args.output)


if __name__ == "__main__":
    asyncio.run(main())
