"""Restore must wait for complete requests and exclude new library users."""

import asyncio

import pytest
from fastapi import FastAPI

from app.core.library_activity import LibraryActivity, LibraryActivityMiddleware, LibraryBusyError


def test_restore_waits_for_stream_and_rejects_new_requests():
    async def scenario():
        app = FastAPI()
        activity = LibraryActivity()
        app.state.library_activity = activity
        streaming = asyncio.Event()
        release = asyncio.Event()
        restored = asyncio.Event()

        async def endpoint(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"first", "more_body": True})
            streaming.set()
            await release.wait()
            await send({"type": "http.response.body", "body": b"last"})

        middleware = LibraryActivityMiddleware(endpoint)

        async def request(messages):
            async def receive():
                return {"type": "http.request", "body": b""}

            async def send(message):
                messages.append(message)

            await middleware(
                {"type": "http", "path": "/api/chat", "method": "POST", "app": app},
                receive,
                send,
            )

        async def restore():
            async with activity.exclusive_restore(timeout=1):
                restored.set()

        first_messages = []
        first = asyncio.create_task(request(first_messages))
        await streaming.wait()
        restoring = asyncio.create_task(restore())
        try:
            await asyncio.sleep(0.01)
            assert not restored.is_set()
            rejected_messages = []
            await request(rejected_messages)
            assert rejected_messages[0]["status"] == 503
            release.set()
            await asyncio.wait_for(first, 1)
            await asyncio.wait_for(restoring, 1)
            assert restored.is_set()
            assert first_messages[-1]["body"] == b"last"
            next_messages = []
            await request(next_messages)
            assert next_messages[0]["status"] == 200
        finally:
            release.set()
            await first
            await restoring

    asyncio.run(scenario())


def test_busy_restore_timeout_reopens_admission():
    async def scenario():
        activity = LibraryActivity()
        assert await activity.admit()
        try:
            with pytest.raises(LibraryBusyError):
                async with activity.exclusive_restore(timeout=0.01):
                    pytest.fail("restore activated while a request was using the library")
            assert await activity.admit()
            await activity.release()
        finally:
            await activity.release()

    asyncio.run(scenario())


def test_cancelled_restore_reopens_admission():
    async def scenario():
        activity = LibraryActivity()
        assert await activity.admit()

        async def restore():
            async with activity.exclusive_restore(timeout=1):
                pytest.fail("restore activated while busy")

        restoring = asyncio.create_task(restore())
        await asyncio.sleep(0)
        restoring.cancel()
        with pytest.raises(asyncio.CancelledError):
            await restoring
        assert await activity.admit()
        await activity.release()
        await activity.release()

    asyncio.run(scenario())
