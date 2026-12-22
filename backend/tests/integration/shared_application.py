"""Reuse one built FastAPI application across the tests of a process.

Building the application registers every route and takes longer than most tests.
``application_for`` builds it once per distinct settings and hands it out again
with everything a test may have added to it taken away: routes, middleware,
exception handlers, dependency overrides and the middleware stack.

The build reads the settings (prefix, documentation pages, HSTS, the web app),
so a test that swaps them before it asks for the ``app`` fixture gets an
application built from its own settings, never the shared one.
"""

import gc
from collections import deque
from dataclasses import dataclass, field

from fastapi import FastAPI
from starlette.datastructures import State

from eneo.main.config import Settings
from eneo.server.main import get_application


def exempt_live_objects_from_gc() -> None:
    """Leave every object alive now out of later garbage collections.

    The imported modules and the application are some million objects that live
    as long as the process. Without this, the full collection after each test
    walks all of them. What a test creates is still collected.
    """
    gc.collect()
    gc.freeze()


@dataclass
class _BuiltApplication:
    settings: Settings
    application: FastAPI = field(default_factory=get_application)

    def __post_init__(self) -> None:
        self._routes = list(self.application.router.routes)
        self._middleware = list(self.application.user_middleware)
        self._exception_handlers = dict(self.application.exception_handlers)

    def restored(self) -> FastAPI:
        application = self.application
        application.router.routes[:] = self._routes
        application.user_middleware[:] = self._middleware
        application.exception_handlers = dict(self._exception_handlers)
        application.dependency_overrides = {}
        application.state = State()
        application.openapi_schema = None
        # Starlette refuses add_middleware once the stack is built; the next
        # request builds it again.
        application.middleware_stack = None
        return application


# A few entries: the shared settings plus the variants of a file that swaps them.
_built: deque[_BuiltApplication] = deque(maxlen=4)


def application_for(settings: Settings) -> FastAPI:
    """The application built from ``settings``, without what earlier tests added.

    ``settings`` must be the installed ones: the build reads the singleton.
    """
    for built in _built:
        if built.settings == settings:
            return built.restored()
    # A copy: tests change attributes of the shared settings object in place.
    built = _BuiltApplication(settings.model_copy())
    _built.append(built)
    exempt_live_objects_from_gc()
    return built.restored()
