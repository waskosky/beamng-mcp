"""One serialized game MCP session per companion, shared by read and control operations."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams

from ..errors import SimulatorConnectionError

RETAIL_ENDPOINT = "http://127.0.0.1:29292/mcp"


@dataclass
class GamePeer:
    session: ClientSession
    server: dict[str, Any]
    names: frozenset[str]
    build: str | None = None

    def check_build(self, build: str) -> None:
        if self.build and build != self.build:
            raise ValueError("Game build changed. Reconnect to the intended game.")
        self.build = build


Result = dict[str, Any]
Request = tuple[Callable[[GamePeer], Awaitable[Result]], asyncio.Future[Result]]


class RetailSession:
    """The same task enters and exits the SDK's asynchronous context managers.

    A timeout or cancellation drops the connection. Never resend a call that may
    have reached the game. Request-specific data is always read from the game.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[Request | None] = asyncio.Queue(maxsize=1)

    async def _serve(self) -> None:
        start = time.perf_counter()
        async with (
            httpx.AsyncClient(trust_env=False, timeout=5) as client,
            streamable_http_client(RETAIL_ENDPOINT, http_client=client) as (reader, writer, _),
            ClientSession(reader, writer) as session,
        ):
            hello = await session.initialize()
            if hello.serverInfo.name != "beamng-game":
                raise ValueError("The loopback endpoint is not the BeamNG game MCP server")
            names: set[str] = set()
            seen: set[str] = set()
            cursor = None
            for _ in range(16):
                page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
                names.update(t.name for t in page.tools)
                cursor = page.nextCursor
                if cursor is None:
                    break
                if not cursor or cursor in seen:
                    raise ValueError("Repeated retail tools cursor")
                seen.add(cursor)
            else:
                raise ValueError("Too many retail tool pages")
            peer = GamePeer(
                session, hello.serverInfo.model_dump(exclude_none=True), frozenset(names)
            )
            setup = time.perf_counter() - start
            count = 0
            while True:
                try:
                    async with asyncio.timeout(120):
                        item = await self._queue.get()
                except TimeoutError:
                    return
                if item is None:
                    return
                work, reply = item
                if reply.cancelled():
                    return
                before = time.perf_counter()
                result = await work(peer)
                result["nativeTransport"] = dict(
                    reused=count > 0,
                    discoveryMs=round(1000 * setup, 2) if not count else 0,
                    requestMs=round(1000 * (time.perf_counter() - before), 2),
                )
                count += 1
                if not reply.done():
                    reply.set_result(result)

    async def _discard(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._queue = asyncio.Queue(maxsize=1)

    async def close(self) -> None:
        async with self._lock:
            task = self._task
            if task and not task.done() and self._queue.empty():
                self._queue.put_nowait(None)
                await asyncio.wait({task}, timeout=2)
            await self._discard()

    async def execute(self, work: Callable[[GamePeer], Awaitable[Result]]) -> Result:
        async with self._lock:
            if self._task is None or self._task.done():
                await self._discard()
                self._task = asyncio.create_task(self._serve(), name="retail-game-link")
            task = self._task
            reply: asyncio.Future[Result] = asyncio.get_running_loop().create_future()
            self._queue.put_nowait((work, reply))
            try:
                async with asyncio.timeout(10):
                    waiting: set[asyncio.Future[Any]] = {task, reply}
                    await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                    if reply.done():
                        return reply.result()
                    task.result()
                    raise SimulatorConnectionError("Game session ended before responding")
            except BaseException:
                reply.cancel()
                await self._discard()
                raise
