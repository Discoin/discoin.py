from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

import aiohttp

from ._decoding import as_object, parse_json, read
from ._transport import Transport
from .errors import ApiError, InvalidDataError

PATH = "/events/live"
LONGEST_SILENCE_SECONDS = 60
TOO_MANY_REQUESTS_WAIT_SECONDS = 60
UNAUTHORIZED = 401
CLOSED_AS_UNAUTHORIZED = 4401
CLOSED_FOR_THIS_BOT = 4409
CLOSED_AS_TOO_MANY_REQUESTS = 4429


class LiveFeedClosed(Exception):
    pass


class LiveFeedInterrupted(Exception):
    def __init__(self, reason: str, wait_seconds: int | None = None) -> None:
        super().__init__(reason)
        self.wait_seconds = wait_seconds


class LiveFeed:
    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        self._socket = socket

    async def next_events(self) -> list[Any]:
        message = await self._next_message()
        if message.type == aiohttp.WSMsgType.CLOSE:
            raise _reason_to_end(message.data, message.extra)

        if message.type != aiohttp.WSMsgType.TEXT:
            raise LiveFeedInterrupted("The connection broke")

        try:
            return read(as_object(parse_json(message.data)), "events", list)
        except InvalidDataError as error:
            raise LiveFeedInterrupted(str(error)) from error

    async def _next_message(self) -> aiohttp.WSMessage:
        try:
            return await asyncio.wait_for(
                self._answer_pings_until_message(), LONGEST_SILENCE_SECONDS
            )
        except asyncio.TimeoutError as error:
            raise LiveFeedInterrupted(
                f"No message for {LONGEST_SILENCE_SECONDS} seconds"
            ) from error

    async def _answer_pings_until_message(self) -> aiohttp.WSMessage:
        while True:
            message = await self._socket.receive()

            if message.type == aiohttp.WSMsgType.PING:
                # A connection that broke since the ping came can still have messages waiting behind it.
                with suppress(ConnectionResetError):
                    await self._socket.pong(message.data)
            elif message.type != aiohttp.WSMsgType.PONG:
                return message


@asynccontextmanager
async def open_live_feed(transport: Transport) -> AsyncIterator[LiveFeed]:
    socket = await _connect(transport)

    try:
        yield LiveFeed(socket)
    finally:
        await socket.close()


async def _connect(transport: Transport) -> aiohttp.ClientWebSocketResponse:
    try:
        return await transport.open_socket(PATH)
    except asyncio.TimeoutError as error:
        raise LiveFeedInterrupted("Connecting took too long") from error
    except aiohttp.WSServerHandshakeError as error:
        raise LiveFeedInterrupted(f"HTTP {error.status}") from error
    except aiohttp.ClientError as error:
        raise LiveFeedInterrupted(str(error) or type(error).__name__) from error


def _reason_to_end(code: int, reason: str) -> Exception:
    if code == CLOSED_AS_UNAUTHORIZED:
        return ApiError(UNAUTHORIZED, reason)

    if code == CLOSED_FOR_THIS_BOT:
        return LiveFeedClosed()

    if code == CLOSED_AS_TOO_MANY_REQUESTS:
        return LiveFeedInterrupted(reason, TOO_MANY_REQUESTS_WAIT_SECONDS)

    return LiveFeedInterrupted(f"The connection was closed with code {code}")
