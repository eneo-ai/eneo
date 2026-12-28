"""The same dates are the same days on every statistics page.

Both web apps state a period as two dates. Every endpoint behind their statistics is
asked about one day here, and has to count exactly what happened on that day where the
installation is.

The insights of one assistant or group chat take the conversations that began on the
day, with the questions in them; the other endpoints take the questions asked on it.
Here every question is asked when its conversation begins, so both are the same.
"""

import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from eneo.ai_models.completion_models.completion_model import Completion
from eneo.analysis.analysis import AskAnalysis
from eneo.assistants.assistant import Assistant
from eneo.database.tables.app_table import AppRuns
from eneo.database.tables.assistant_table import Assistants
from eneo.database.tables.questions_table import QuestionFeedback, Questions
from eneo.database.tables.sessions_table import Sessions
from eneo.main.config import get_settings, set_settings
from eneo.main.models import ModelId
from eneo.users.user import UserAdd, UserState

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

Get = Callable[..., Awaitable[dict[str, Any]]]


@pytest.fixture
def clocks() -> Iterator[Callable[[str, str], None]]:
    """The installation's time zone, and the one its server process happens to be in."""
    original = get_settings()

    def in_zones(installation: str, process: str) -> None:
        set_settings(original.model_copy(update={"default_timezone": installation}))
        environment.setenv("TZ", process)
        time.tzset()

    with pytest.MonkeyPatch.context() as environment:
        yield in_zones
    time.tzset()
    set_settings(original)


@pytest.fixture
async def get(client, db_container, admin_user, patch_auth_service_jwt) -> Get:
    async with db_container() as container:
        token = container.auth_service().create_access_token_for_user(admin_user)
    client.headers["Authorization"] = f"Bearer {token}"

    async def _get(path: str, **params: object) -> dict[str, Any]:
        response = await client.get(f"/api/v1{path}", params=params)
        assert response.status_code == 200, (path, response.text)
        return response.json()

    return _get


def _moments(day: date, zone: ZoneInfo) -> dict[str, datetime]:
    """The day's first and last moment, and the moments next to them outside it."""
    begins, ends = (
        datetime.combine(d, datetime.min.time(), zone).astimezone(timezone.utc)
        for d in (day, day + timedelta(days=1))
    )
    instant = timedelta(microseconds=1)
    return {
        "just before": begins - instant,
        "first": begins,
        "last": ends - instant,
        "just after": ends,
    }


@pytest.mark.parametrize(
    ("installation", "process", "day"),
    [
        pytest.param("Europe/Stockholm", "UTC", "2026-12-22", id="winter"),
        pytest.param("Europe/Stockholm", "UTC", "2026-07-01", id="summer"),
        pytest.param("Europe/Stockholm", "UTC", "2026-03-29", id="23-hour-day"),
        pytest.param("Europe/Stockholm", "UTC", "2026-10-25", id="25-hour-day"),
        pytest.param("America/New_York", "UTC", "2026-12-22", id="installed-elsewhere"),
        pytest.param(
            "Europe/Stockholm", "Asia/Kolkata", "2026-12-22", id="server-elsewhere"
        ),
    ],
)
async def test_every_page_counts_the_same_day(
    client,
    get: Get,
    clocks,
    db_container,
    admin_user,
    completion_model_factory,
    app_factory,
    monkeypatch,
    installation: str,
    process: str,
    day: str,
):
    clocks(installation, process)
    first_day = date.fromisoformat(day)
    moments = _moments(first_day, ZoneInfo(installation))
    names = list(moments)
    users: list[UUID] = []
    assistant_id = uuid4()

    created = await client.post("/api/v1/spaces/", json={"name": "Statistics"})
    assert created.status_code == 201, created.text
    space_id = UUID(created.json()["id"])

    async with db_container() as container:
        session = container.session()
        chat_model = await completion_model_factory(session, "chat")
        app_model = await completion_model_factory(session, "app")
        app = await app_factory(session, "App", app_model.id, space_id)

        def assistant(**values: object) -> dict[str, object]:
            return {
                "name": "Assistant",
                "user_id": admin_user.id,
                "space_id": space_id,
                "completion_model_id": chat_model.id,
                "logging_enabled": False,
                "is_default": False,
                "published": False,
                **values,
            }

        await session.execute(
            sa.insert(Assistants).values(
                assistant(
                    id=assistant_id,
                    insight_enabled=True,
                    created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
                )
            )
        )
        # What happens at moment i happens 2**i times, so a total tells which moments
        # it is made of.
        for i, (name, at) in enumerate(moments.items()):
            user = await container.user_repo().add(
                UserAdd(
                    email=f"{i}@example.com",
                    username=name,
                    state=UserState.ACTIVE,
                    tenant_id=admin_user.tenant_id,
                    roles=[ModelId(id=role.id) for role in admin_user.roles],
                )
            )
            users.append(user.id)
            session_id = uuid4()
            await session.execute(
                sa.insert(Sessions).values(
                    id=session_id,
                    name=name,
                    user_id=user.id,
                    assistant_id=assistant_id,
                    created_at=at,
                )
            )
            questions = [
                {
                    "id": uuid4(),
                    "question": name,
                    "answer": "-",
                    "num_tokens_question": 1,
                    "num_tokens_answer": 0,
                    "completion_model_id": chat_model.id,
                    "session_id": session_id,
                    "tenant_id": admin_user.tenant_id,
                    "assistant_id": assistant_id,
                    "created_at": at,
                }
                for _ in range(2**i)
            ]
            await session.execute(sa.insert(Questions), questions)
            await session.execute(
                sa.insert(QuestionFeedback),
                [
                    {"question_id": question["id"], "value": 1, "user_id": user.id}
                    for question in questions
                ],
            )
            await session.execute(
                sa.insert(AppRuns).values(
                    tenant_id=admin_user.tenant_id,
                    user_id=user.id,
                    app_id=app.id,
                    completion_model_id=app_model.id,
                    num_tokens_input=2**i,
                    num_tokens_output=0,
                    created_at=at,
                )
            )
            await session.execute(
                sa.insert(Assistants),
                [assistant(id=uuid4(), created_at=at) for _ in range(2**i)],
            )

    prompts: list[str] = []

    async def answer(self, *, prompt: str = "", **_):
        prompts.append(prompt)
        return type("Response", (), {"completion": Completion(text="-", stop=True)})()

    monkeypatch.setattr(Assistant, "get_response", answer)

    async def ask(path: str, **params: object) -> set[str]:
        prompts.clear()
        response = await client.post(
            f"/api/v1{path}",
            params=params,
            json=AskAnalysis(question="?", stream=False).model_dump(),
        )
        assert response.status_code == 200, (path, response.text)
        return {name for name in names if f'"""{name}"""' in "".join(prompts)}

    def of_total(total: int) -> set[str]:
        return {name for i, name in enumerate(names) if total >> i & 1}

    next_day = (first_day + timedelta(days=1)).isoformat()
    start_end = {"start_date": day, "end_date": next_day}
    from_to = {"from_date": day, "to_date": next_day, "include_followups": False}
    of_assistant = f"/analysis/assistants/{assistant_id}"
    insights = "/analysis/conversation-insights/"

    counted: dict[str, set[str]] = {}

    by_hour = await get("/analysis/metadata-statistics/aggregated/", **start_end)
    listed = await get("/analysis/metadata-statistics/", **start_end)
    for kind in ("assistants", "questions"):
        total = sum(hour["count"] for hour in by_hour[kind])
        counted[f"overview, {kind} by hour"] = of_total(total)
        counted[f"overview, {kind}"] = of_total(len(listed[kind]))

    tokens = await get("/token-usage/", **start_end)
    # The answer says which moments the dates were, whatever clock its reader has.
    answered = [datetime.fromisoformat(tokens[end]) for end in start_end]
    assert answered == [moments["first"], moments["just after"]]
    for model in tokens["models"]:
        total = model["total_token_usage"]
        counted[f"usage, {model['model_name']} model"] = of_total(total)

    by_user = await get("/token-usage/users", per_page=100, **start_end)
    counted["usage, users"] = {
        user["username"] for user in by_user["users"] if user["total_tokens"]
    }
    of_users: dict[str, set[str]] = {"summary": set(), "models": set()}
    for name, user_id in zip(names, users):
        summary = await get(f"/token-usage/users/{user_id}/summary", **start_end)
        models = await get(f"/token-usage/users/{user_id}", **start_end)
        if summary["user"]["total_tokens"]:
            of_users["summary"].add(name)
        if models["total_token_usage"]:
            of_users["models"].add(name)
    counted |= {f"usage, one user's {part}": of for part, of in of_users.items()}

    questions_page = await get(f"{of_assistant}/questions/", limit=100, **from_to)
    question_list = await get(f"{of_assistant}/", **from_to)
    for part, body in {"page": questions_page, "list": question_list}.items():
        counted[f"assistant, questions {part}"] = {
            question["question"] for question in body["items"]
        }
    ratings = await get(
        f"{of_assistant}/feedback/", **{**from_to, "include_followups": True}
    )
    counted["assistant, ratings"] = of_total(ratings["positive"])
    counted["assistant, analysis"] = await ask(f"{of_assistant}/", **from_to)

    figures = await get(
        insights, assistant_id=assistant_id, start_time=day, end_time=next_day
    )
    counted["conversations, figures"] = of_total(figures["total_questions"])
    counted["conversations, ratings"] = of_total(figures["feedback"]["positive"])
    conversations = await get(
        f"{insights}sessions/", assistant_id=assistant_id, limit=100, **start_end
    )
    counted["conversations, list"] = {item["name"] for item in conversations["items"]}
    counted["conversations, analysis"] = await ask(
        insights, assistant_id=assistant_id, **from_to
    )

    activity = await get("/analysis/assistant-activity/", **start_end)

    assert counted == dict.fromkeys(counted, {"first", "last"})
    assert activity["active_user_count"] == 2


async def test_hours_begin_where_the_installation_is(
    get: Get, clocks, db_container, admin_user, assistant_factory
):
    """Half and quarter hours from UTC, an hour elsewhere is not an hour here."""
    clocks("Asia/Kathmandu", "UTC")
    async with db_container() as container:
        await assistant_factory(
            container.session(),
            "Assistant",
            None,
            created_at=datetime.fromisoformat("2026-12-22T00:20:00+05:45"),
        )

    by_hour = await get(
        "/analysis/metadata-statistics/aggregated/",
        start_date="2026-12-22",
        end_date="2026-12-23",
    )

    [hour] = by_hour["assistants"]
    assert datetime.fromisoformat(hour["created_at"]) == datetime.fromisoformat(
        "2026-12-22T00:00:00+05:45"
    )
