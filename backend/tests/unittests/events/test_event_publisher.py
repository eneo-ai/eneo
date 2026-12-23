import json
import logging
from uuid import uuid4

import pytest

from eneo.events import EventHandler, EventPublisher, ModelMigrationCompleted
from eneo.events.model_events import DomainEvent
from eneo.main.logging import OTELJSONFormatter
from tests.log_capture import SENTINEL, chained_error, emitted, logged_errors


@pytest.mark.asyncio
async def test_a_published_event_reaches_the_log_with_its_fields():
    event = ModelMigrationCompleted(
        migration_id=uuid4(), migrated_count=3, duration_seconds=1.5
    )

    with emitted() as records:
        await EventPublisher().publish(event)

    [record] = records
    assert record.levelno == logging.INFO
    assert record.getMessage() == "Domain event published: ModelMigrationCompleted"
    line = OTELJSONFormatter().format(record)
    json.loads(line)
    assert str(event.migration_id) in line


@pytest.mark.asyncio
async def test_a_handler_that_fails_is_told_and_stops_no_other():
    handled: list[DomainEvent] = []

    class Broken(EventHandler):
        async def handle(self, event: DomainEvent) -> None:
            raise chained_error()

    class Working(EventHandler):
        async def handle(self, event: DomainEvent) -> None:
            handled.append(event)

    publisher = EventPublisher()
    publisher.register_handler("ModelMigrationCompleted", Broken())
    publisher.register_handler("ModelMigrationCompleted", Working())
    event = ModelMigrationCompleted(
        migration_id=uuid4(), migrated_count=1, duration_seconds=0.1
    )

    with emitted() as records:
        await publisher.publish(event)

    assert handled == [event]
    [failure] = logged_errors(records)
    assert failure.getMessage().startswith("Broken failed for ModelMigrationCompleted")
    assert SENTINEL not in OTELJSONFormatter().format(failure)
