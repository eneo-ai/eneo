"""Regression tests for the application shared by integration tests."""

import gc
import weakref

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from eneo.database.database import get_session
from eneo.main.config import get_settings, set_settings
from tests.integration.shared_application import BuiltApplication, SharedApplications


class _Marker:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


def test_changes_are_removed_on_exit_even_after_failure(shared_applications):
    with pytest.raises(RuntimeError, match="test failed"):
        with shared_applications.borrow() as application:
            routes = list(application.routes)
            middleware = list(application.user_middleware)
            handlers = dict(application.exception_handlers)

            application.add_api_route("/left-behind", lambda: {"left": "behind"})
            application.add_middleware(_Marker)
            application.add_exception_handler(KeyError, lambda _request, _error: None)
            application.dependency_overrides[get_session] = lambda: None
            application.state.left = "behind"
            assert TestClient(application).get("/api/livez").status_code == 200
            assert application.middleware_stack is not None
            raise RuntimeError("test failed")

    # Cleanup must happen before the next test asks for an app.
    assert application.routes == routes
    assert application.user_middleware == middleware
    assert application.exception_handlers == handlers
    assert application.dependency_overrides == {}
    assert not hasattr(application.state, "left")
    assert application.middleware_stack is None


def test_included_router_and_its_lifespan_are_released(shared_applications):
    with shared_applications.borrow() as application:
        router = application.router
        lifespan = router.lifespan_context
        startup = list(router.on_startup)
        shutdown = list(router.on_shutdown)
        probe = APIRouter()
        probe.add_api_route("/probe", lambda: None)
        probe.add_event_handler("startup", lambda: None)
        probe.add_event_handler("shutdown", lambda: None)
        application.include_router(probe)
        reference = weakref.ref(probe)
        del probe

    assert router.lifespan_context is lifespan
    assert router.on_startup == startup
    assert router.on_shutdown == shutdown
    gc.collect()
    assert reference() is None


def test_other_settings_get_an_application_built_from_them(shared_applications):
    original = get_settings()
    with shared_applications.borrow() as shared:
        assert TestClient(shared).get("/api/v1/runtime-config").status_code == 200

    set_settings(original.model_copy(update={"api_prefix": "/other"}))
    try:
        with shared_applications.borrow() as other:
            assert other is not shared
            assert TestClient(other).get("/other/runtime-config").status_code == 200
        with shared_applications.borrow() as again:
            assert again is other
    finally:
        set_settings(original)

    with shared_applications.borrow() as restored:
        assert restored is shared


def test_default_survives_eviction_and_old_variants_are_collectible(monkeypatch):
    # Exercise eviction with small FastAPI apps instead of building the full
    # Eneo route tree five times.
    monkeypatch.setattr("tests.integration.shared_application.get_application", FastAPI)
    applications = SharedApplications(BuiltApplication())
    original = get_settings()
    with applications.borrow() as shared:
        default = shared

    variants = []
    try:
        for index in range(4):
            set_settings(original.model_copy(update={"api_prefix": f"/v{index}"}))
            with applications.borrow() as variant:
                variants.append(weakref.ref(variant))
    finally:
        set_settings(original)

    gc.collect()
    assert variants[0]() is None
    with applications.borrow() as again:
        assert again is default


def test_in_place_settings_changes_do_not_change_the_cache_key(monkeypatch):
    monkeypatch.setattr("tests.integration.shared_application.get_application", FastAPI)
    settings = get_settings()
    monkeypatch.setattr(settings, "trusted_proxy_headers", [])
    applications = SharedApplications(BuiltApplication())
    with applications.borrow() as shared:
        default = shared
    settings.trusted_proxy_headers.append("x-forwarded-for")
    with applications.borrow() as variant:
        assert variant is not default


def test_fresh_app_is_separate_from_the_session_app(fresh_app, shared_applications):
    with shared_applications.borrow() as shared:
        assert fresh_app is not shared
