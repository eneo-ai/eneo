"""The application reused between tests carries nothing over from a test."""

from fastapi.testclient import TestClient

from eneo.database.database import get_session
from eneo.main.config import get_settings, set_settings
from tests.integration.shared_application import application_for


class _Marker:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


def test_what_a_test_adds_is_gone_for_the_next_one():
    application = application_for(get_settings())
    routes = list(application.routes)
    middleware = list(application.user_middleware)
    handlers = dict(application.exception_handlers)

    application.add_api_route("/left-behind", lambda: {"left": "behind"})
    application.add_middleware(_Marker)
    application.add_exception_handler(KeyError, lambda _request, _error: None)
    application.dependency_overrides[get_session] = lambda: None
    application.state.left = "behind"
    TestClient(application).get("/api/livez")
    assert application.middleware_stack is not None

    again = application_for(get_settings())

    assert again is application
    assert again.routes == routes
    assert again.user_middleware == middleware
    assert again.exception_handlers == handlers
    assert again.dependency_overrides == {}
    assert not hasattr(again.state, "left")
    assert again.middleware_stack is None


def test_other_settings_get_an_application_built_from_them():
    original = get_settings()
    shared = application_for(original)
    set_settings(original.model_copy(update={"api_prefix": "/other"}))
    try:
        other = application_for(get_settings())
    finally:
        set_settings(original)

    assert other is not shared
    assert TestClient(other).get("/other/runtime-config").status_code == 200
    assert application_for(original) is shared
