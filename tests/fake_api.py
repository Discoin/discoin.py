"""The local server and the base data of the tests."""

import asyncio
import contextlib
import json
import socket
from copy import deepcopy
from dataclasses import dataclass, field
from unittest import IsolatedAsyncioTestCase, mock

from aiohttp import web
from aiohttp.test_utils import TestServer

from discoin import DiscoinClient

TOKEN = "live-token"
TEST_TOKEN = "dsc_test_secret"

TRANSACTION_ID = "019a7c3e-5b21-7a4f-9c3d-2e81f0a9b6d4"
OAT_ID = "0198a1c2-7f3e-7b10-9a4d-3c5e8f1b2a60"
TKT_ID = "0198a1c2-7f3e-7c22-8b5e-4d6f9a2c3b71"
USER_ID = "412358906715234305"

TRANSACTION = {
    "id": TRANSACTION_ID,
    "fromCurrencyId": OAT_ID,
    "toCurrencyId": TKT_ID,
    "amount": 250.0,
    "payout": 23.5,
    "status": "Pending",
    "submittedAt": "2026-11-20T14:02:11Z",
    "handledAt": None,
    "fromCurrency": {"abbreviation": "OAT", "name": "Oats", "removed": False},
    "toCurrency": {"abbreviation": "TKT", "name": "Tickets", "removed": False},
    "userId": USER_ID,
}

CURRENCY = {
    "id": OAT_ID,
    "abbreviation": "OAT",
    "name": "Oats",
    "reserve": 1250000.0,
    "active": True,
    "change24h": 0.0213,
    "valueHistory": [0.97, 0.99, 1.02, 1.01, 1.04],
}

TKT_CURRENCY = {**CURRENCY, "id": TKT_ID, "abbreviation": "TKT", "name": "Tickets"}

EVENT = {
    "id": 41,
    "attempt": 1,
    "event": "transaction.created",
    "test": False,
    "transaction": {
        "id": TRANSACTION_ID,
        "userId": USER_ID,
        "fromCurrencyId": OAT_ID,
        "toCurrencyId": TKT_ID,
        "amount": 250.0,
        "payout": 23.5,
        "status": "Pending",
        "submittedAt": "2026-11-20T14:02:11.507000Z",
        "handledAt": None,
    },
}


def unused_url():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))

        return f"http://127.0.0.1:{probe.getsockname()[1]}"


def without(data, name):
    return {key: value for key, value in data.items() if key != name}


def event(event_id):
    return {**deepcopy(EVENT), "id": event_id}


def transaction(transaction_id):
    return {**deepcopy(TRANSACTION), "id": transaction_id}


def undone(transaction_id, action="GiveBack"):
    return {**transaction(transaction_id), "action": action}


@dataclass(frozen=True)
class SeenRequest:
    method: str
    target: str
    headers: dict
    body: bytes

    @property
    def route(self):
        return f"{self.method} {self.target}"


@dataclass(frozen=True)
class Answer:
    status: int = 200
    body: bytes = b""
    headers: dict = field(default_factory=dict)

    async def send(self, request):
        return web.Response(status=self.status, body=self.body, headers=self.headers)


def json_answer(data, status=200, headers=None):
    return Answer(
        status,
        json.dumps(data).encode(),
        {"Content-Type": "application/json", **(headers or {})},
    )


NO_CONTENT = Answer(204, headers={"Content-Type": "application/json"})
SERVER_ERROR = json_answer(
    {"status": 500, "message": "Something went wrong.", "field": None}, 500
)


class DroppedConnection:
    async def send(self, request):
        request.transport.abort()

        return web.Response()


class NoAnswer:
    async def send(self, request):
        await asyncio.Event().wait()


@dataclass(frozen=True)
class BrokenBody:
    status: int

    async def send(self, request):
        response = web.StreamResponse(
            status=self.status, headers={"Content-Length": "1000", "Retry-After": "7"}
        )
        await response.prepare(request)
        await response.write(b'{"id": "019a')
        request.transport.close()

        return response


@dataclass(frozen=True)
class Message:
    """A message of the live feed, sent when the bot waits for one, after some seconds of the fake clock."""

    events: tuple = ()
    after: float = 0

    @property
    def text(self):
        return json.dumps({"events": list(self.events)})

    async def play(self, socket):
        await socket.send_str(self.text)


@dataclass(frozen=True)
class BadMessage:
    """A message that makes the bot end the connection."""

    text: str
    after: float = 0

    async def play(self, socket):
        await socket.send_str(self.text)
        await socket.receive()


@dataclass(frozen=True)
class Close:
    code: int
    reason: str = ""
    after: float = 0

    async def play(self, socket):
        await socket.close(code=self.code, message=self.reason.encode())


class Break:
    after = 0

    async def play(self, socket):
        socket._req.transport.abort()


@dataclass(frozen=True)
class PingThenBreak:
    """A message, and while the bot still works on it, a ping and the end of the connection."""

    events: tuple
    after: float = 0

    async def play(self, socket):
        await Message(self.events).play(socket)
        await socket.ping()
        await asyncio.sleep(0.05)
        await Break().play(socket)


@dataclass(frozen=True)
class LastWords:
    """A ping, more messages, a close code and the end of the connection, all while the bot still works on the first message."""

    messages: tuple
    code: int
    after: float = 0

    async def play(self, socket):
        first, *others = self.messages
        await first.play(socket)
        await asyncio.sleep(0.05)
        await socket.ping()

        for message in others:
            await message.play(socket)

        await socket._writer.close(self.code, b"")
        socket._req.transport.close()


class OnlyPings:
    """Pings for a second, and never sends a message."""

    after = 0

    async def play(self, socket):
        with contextlib.suppress(ConnectionResetError):
            for _ in range(20):
                await socket.ping()
                await asyncio.sleep(0.05)


LOOKUPS = {
    "/api/currencies/oat": json_answer(CURRENCY),
    "/api/currencies/tkt": json_answer(TKT_CURRENCY),
}


class FakeApi:
    """Answers the lookups of OAT and TKT by itself, gives the scripted answers in order to the rest, and remembers each request."""

    def __init__(self):
        self.answers = []
        self.answers_by_route = {}
        self.requests = []
        # What each connection of the live feed gets: a list of steps, or an answer that refuses it.
        # A connection without a script gets one empty message, and then nothing more
        self.connections = []
        self.opened = []
        self.close_code = None
        self.bot_waits = asyncio.Event()
        self.idle = asyncio.Event()
        self.clock = None
        application = web.Application()
        application.router.add_route("*", "/{path:.*}", self._answer)
        self.server = TestServer(application)

    async def _serve_live_feed(self, request):
        self.opened.append(
            SeenRequest(request.method, request.raw_path, dict(request.headers), b"")
        )
        script = self.connections.pop(0) if self.connections else [Message()]
        if not isinstance(script, list):
            return await script.send(request)

        socket = web.WebSocketResponse()
        await socket.prepare(request)

        for step in script:
            await self.bot_waits.wait()
            self.bot_waits.clear()
            self.clock.time += step.after
            await step.play(socket)

            if not isinstance(step, Message):
                return socket

        idle = asyncio.create_task(self._set_idle())
        await socket.receive()
        idle.cancel()
        self.close_code = socket.close_code

        return socket

    async def _set_idle(self):
        await self.bot_waits.wait()
        self.idle.set()

    async def _answer(self, request):
        if request.headers.get("Upgrade") == "websocket":
            return await self._serve_live_feed(request)

        self.requests.append(
            SeenRequest(
                request.method,
                request.raw_path,
                dict(request.headers),
                await request.read(),
            )
        )

        return await self._next_answer(request).send(request)

    def _next_answer(self, request):
        lookup = LOOKUPS.get(request.raw_path.lower())
        if lookup is not None:
            return lookup

        for_this_route = self.answers_by_route.get(self.routes[-1])
        if for_this_route:
            return for_this_route.pop(0)

        return self.answers.pop(0)

    @property
    def base_url(self):
        return str(self.server.make_url("/api"))

    @property
    def routes(self):
        return [request.route.replace("/api", "", 1) for request in self.requests]

    @property
    def requests_after_lookups(self):
        return [
            request
            for request in self.requests
            if request.target.lower() not in LOOKUPS
        ]


class FakeWait:
    """Records each wait without waiting, and moves its own clock instead. The last allowed one never ends, so a loop stops there."""

    def __init__(self):
        self.seconds = []
        self.last = None
        self.reached_last = asyncio.Event()
        self.time = 0

    def now(self):
        return self.time

    async def wait(self, seconds):
        self.seconds.append(seconds)
        await asyncio.sleep(0)

        if len(self.seconds) == self.last:
            self.reached_last.set()
            await asyncio.Event().wait()

        self.time += seconds


class ApiTestCase(IsolatedAsyncioTestCase):
    client_class = DiscoinClient

    async def asyncSetUp(self):
        self.api = FakeApi()
        await self.api.server.start_server()
        self.addAsyncCleanup(self.api.server.close)

        self.wait = FakeWait()
        self.api.clock = self.wait
        for name in ("now", "wait"):
            patch = mock.patch(f"discoin._waiting.{name}", getattr(self.wait, name))
            patch.start()
            self.addCleanup(patch.stop)

        self.client = self.new_client()

    def new_client(self, **options):
        client = self.client_class(
            options.pop("token", TOKEN),
            **{"base_url": self.api.base_url, **options},
        )
        self.addAsyncCleanup(client.close)

        return client

    def script(self, *answers):
        self.api.answers = list(answers)

    async def run_until_wait(self, count, loop):
        """Run a loop up to its wait number ``count``, stop it there, and check that it ends as a cancelled call."""
        self.wait.last = count
        task = asyncio.create_task(loop)
        reached = asyncio.create_task(self.wait.reached_last.wait())
        await asyncio.wait(
            [task, reached], return_when=asyncio.FIRST_COMPLETED, timeout=10
        )
        reached.cancel()

        if task.done():
            task.result()

        self.assertTrue(self.wait.reached_last.is_set(), "the loop never got there")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
