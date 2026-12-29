"""Reuse the integration suite's FastAPI app without retaining test resources."""

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI
from starlette.datastructures import State

from eneo.main.config import get_settings
from eneo.server.main import get_application


class BuiltApplication:
    def __init__(self) -> None:
        # Tests also mutate list fields on the installed settings in place.
        self.settings = get_settings().model_copy(deep=True)
        self.application = get_application()
        router = self.application.router
        self._routes = list(router.routes)
        # include_router merges the lifespan and copies the event handlers.
        # The merged context can keep the entire test router alive.
        self._lifespan = router.lifespan_context
        self._startup = list(router.on_startup)
        self._shutdown = list(router.on_shutdown)
        self._middleware = list(self.application.user_middleware)
        self._exception_handlers = dict(self.application.exception_handlers)

    def restore(self) -> None:
        application = self.application
        router = application.router
        router.routes[:] = self._routes
        router.lifespan_context = self._lifespan
        router.on_startup[:] = self._startup
        router.on_shutdown[:] = self._shutdown
        application.user_middleware[:] = self._middleware
        application.exception_handlers = dict(self._exception_handlers)
        application.dependency_overrides = {}
        application.state = State()
        application.openapi_schema = None
        # Starlette refuses add_middleware once the stack is built. The next
        # request builds it again with that test's tripwire.
        application.middleware_stack = None


class SharedApplications:
    """Keep the session default even when tests cycle through other settings."""

    def __init__(self, default: BuiltApplication) -> None:
        self._default = default
        self._variants: deque[BuiltApplication] = deque(maxlen=3)

    def _for_current_settings(self) -> BuiltApplication:
        settings = get_settings()
        if self._default.settings == settings:
            return self._default
        for built in self._variants:
            if built.settings == settings:
                return built
        built = BuiltApplication()
        self._variants.append(built)
        return built

    @contextmanager
    def borrow(self) -> Iterator[FastAPI]:
        """Release test-owned objects before the per-test garbage collection."""
        built = self._for_current_settings()
        try:
            yield built.application
        finally:
            built.restore()
