"""Drain API consumers before replacing their SQLite library and services."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi.responses import JSONResponse


class LibraryBusyError(RuntimeError):
    """The library cannot safely enter an exclusive restore operation yet."""


class LibraryActivity:
    """Count complete requests, including response streams, on the app event loop."""

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._active = 0
        self._restoring = False

    async def admit(self) -> bool:
        async with self._condition:
            if self._restoring:
                return False
            self._active += 1
            return True

    async def release(self) -> None:
        async with self._condition:
            self._active -= 1
            self._condition.notify_all()

    @asynccontextmanager
    async def exclusive_restore(self, *, timeout: float = 5.0):
        async with self._condition:
            if self._restoring:
                raise LibraryBusyError("Another library restore is in progress")
            self._restoring = True
            try:
                await asyncio.wait_for(self._condition.wait_for(lambda: self._active == 0), timeout)
            except BaseException as exc:
                self._restoring = False
                self._condition.notify_all()
                if isinstance(exc, TimeoutError):
                    raise LibraryBusyError(
                        "Library requests are still active; retry restore"
                    ) from exc
                raise
        try:
            yield
        finally:
            async with self._condition:
                self._restoring = False
                self._condition.notify_all()


class LibraryActivityMiddleware:
    """Keep requests admitted until their ASGI response and cleanup finish."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or not path.startswith("/api/")
            or (path == "/api/library/restore" and scope.get("method") == "POST")
        ):
            return await self.app(scope, receive, send)
        activity = getattr(scope["app"].state, "library_activity", None)
        if activity is None:
            return await self.app(scope, receive, send)
        if not await activity.admit():
            response = JSONResponse(
                {"detail": "Library restore in progress; retry request"},
                status_code=503,
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
            return await response(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            await activity.release()
