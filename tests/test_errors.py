import asyncio
import errno
import json
import ssl
from decimal import Decimal
from unittest import main

import aiohttp
from fake_api import (
    CURRENCY,
    SERVER_ERROR,
    TKT_CURRENCY,
    TRANSACTION,
    TRANSACTION_ID,
    USER_ID,
    Answer,
    ApiTestCase,
    BrokenBody,
    DroppedConnection,
    NoAnswer,
    json_answer,
    unused_url,
)

from discoin import (
    ApiError,
    InvalidDataError,
    NetworkError,
    OutcomeUnknownError,
)
from discoin._transport import connection_was_never_made

DAILY_CAP_MESSAGE = (
    "This would take the user past TKT's daily cap. "
    "They can send at most 191.02 OAT right now."
)
DAILY_CAP = {
    "status": 400,
    "message": DAILY_CAP_MESSAGE,
    "field": "amount",
    "maxAmount": 191.02,
}
BACKOFF = [1, 2, 4, 8, 16]


def too_many_requests(headers):
    return json_answer(
        {"status": 429, "message": "Slow down.", "field": None}, 429, headers
    )


class LookupsOnly:
    """A server that answers the two lookups with Connection: close, and stops listening right before the second answer."""

    def __init__(self):
        self.answers = [CURRENCY, TKT_CURRENCY]

    @classmethod
    async def start(cls):
        lookups = cls()
        lookups.server = await asyncio.start_server(lookups.answer, "127.0.0.1", 0)
        port = lookups.server.sockets[0].getsockname()[1]
        lookups.base_url = f"http://127.0.0.1:{port}"

        return lookups

    async def answer(self, reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        body = json.dumps(self.answers.pop(0)).encode()

        if not self.answers:
            self.server.close()

        head = f"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: {len(body)}"
        writer.write(f"{head}\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()


class ErrorTests(ApiTestCase):
    async def create(self, client=None, to_currency="TKT"):
        return await (client or self.client).create_transaction(
            user_id=USER_ID,
            from_currency="OAT",
            to_currency=to_currency,
            amount=Decimal(250),
        )

    @property
    def posts(self):
        return [request for request in self.api.requests if request.method == "POST"]

    async def assert_outcome_unknown(self, answer, cause, client=None):
        self.api.requests.clear()
        self.script(answer)

        with self.assertRaises(OutcomeUnknownError) as caught:
            await self.create(client)

        self.assertNotIsInstance(caught.exception, (ApiError, NetworkError))
        self.assertIsInstance(caught.exception.__cause__, cause)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.wait.seconds, [])

    async def test_10_a_daily_cap_gives_every_field_and_is_sent_once(self):
        self.script(json_answer(DAILY_CAP, 400))

        with self.assertRaises(ApiError) as caught:
            await self.create()

        error = caught.exception
        self.assertEqual(error.status, 400)
        self.assertEqual(error.message, DAILY_CAP_MESSAGE)
        self.assertEqual(error.field, "amount")
        self.assertEqual(error.max_amount, Decimal("191.02"))
        self.assertIsNone(error.retry_after)
        self.assertEqual(str(error), f"{DAILY_CAP_MESSAGE} (status 400, field amount)")
        self.assertEqual(len(self.posts), 1)

    async def test_10_a_null_max_amount_keeps_the_message(self):
        self.script(json_answer({**DAILY_CAP, "maxAmount": None}, 400))

        with self.assertRaises(ApiError) as caught:
            await self.create()

        self.assertEqual(caught.exception.message, DAILY_CAP_MESSAGE)
        self.assertIsNone(caught.exception.max_amount)

    async def test_11_a_502_with_html_is_retried_then_raised(self):
        self.script(*[Answer(502, b"<html>Bad gateway</html>")] * 6)

        with (
            self.assertLogs("discoin", "WARNING") as logs,
            self.assertRaises(ApiError) as caught,
        ):
            await self.client.list_currencies()

        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(caught.exception.message, "HTTP 502")
        self.assertEqual(str(caught.exception), "HTTP 502 (status 502)")
        self.assertEqual(len(self.api.requests), 6)
        self.assertEqual(self.wait.seconds, BACKOFF)
        self.assertEqual(
            logs.records[1].getMessage(),
            "GET /currencies failed: HTTP 502 (status 502). Retrying in 2 seconds",
        )

    async def test_11_the_wait_is_never_more_than_30_seconds(self):
        self.script(*[SERVER_ERROR] * 8)

        with self.assertRaises(ApiError):
            await self.new_client(max_retries=7).list_currencies()

        self.assertEqual(self.wait.seconds, [*BACKOFF, 30, 30])

    async def test_11_zero_retries_turns_them_off(self):
        self.script(SERVER_ERROR)

        with self.assertRaises(ApiError):
            await self.new_client(max_retries=0).list_currencies()

        self.assertEqual(len(self.api.requests), 1)

    async def test_11_an_unusable_error_body_still_gives_the_status(self):
        for name, answer in {
            "message is a number": json_answer({"message": 4}, 404),
            "maxAmount is text": json_answer({"message": "a", "maxAmount": "9"}, 404),
            "the body breaks off": BrokenBody(404),
        }.items():
            with self.subTest(name), self.assertRaises(ApiError) as caught:
                self.script(answer)
                await self.client.list_currencies()

            self.assertEqual(caught.exception.message, "HTTP 404")
            self.assertIsNone(caught.exception.max_amount)

        self.assertEqual(caught.exception.retry_after, 7)

    async def test_12_a_429_waits_as_long_as_it_says(self):
        self.script(too_many_requests({"Retry-After": "60"}), json_answer([CURRENCY]))

        self.assertEqual(len(await self.client.list_currencies()), 1)
        self.assertEqual(self.wait.seconds, [60])

    async def test_12_an_unreadable_retry_after_gives_the_usual_wait(self):
        for headers in ({}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}):
            with self.subTest(headers):
                self.wait.seconds.clear()
                self.script(too_many_requests(headers), json_answer([]))
                await self.client.list_currencies()
                self.assertEqual(self.wait.seconds, [1])

    async def test_12_a_5xx_does_not_use_retry_after(self):
        self.script(Answer(503, headers={"Retry-After": "60"}), json_answer([]))

        await self.client.list_currencies()

        self.assertEqual(self.wait.seconds, [1])

    async def test_13_create_on_a_500_has_an_unknown_outcome(self):
        await self.assert_outcome_unknown(SERVER_ERROR, ApiError)

    async def test_13_a_lookup_that_fails_has_a_known_outcome(self):
        self.script(*[SERVER_ERROR] * 6)

        with self.assertRaises(ApiError) as caught:
            await self.create(to_currency="ABC")

        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(self.wait.seconds, BACKOFF)
        self.assertEqual(self.posts, [])

    async def test_14_create_without_an_answer_has_an_unknown_outcome(self):
        await self.assert_outcome_unknown(DroppedConnection(), NetworkError)

        impatient = self.new_client(timeout_seconds=0.2)
        await self.assert_outcome_unknown(NoAnswer(), NetworkError, impatient)

    async def test_14_create_with_an_unreadable_2xx_has_an_unknown_outcome(self):
        await self.assert_outcome_unknown(BrokenBody(201), NetworkError)
        await self.assert_outcome_unknown(Answer(201, b"{}"), InvalidDataError)

    async def test_14_a_timeout_while_connecting_counts_as_sent(self):
        key = mock_connection_key()

        for name, os_error, never_made in [
            ("timeout", TimeoutError(errno.ETIMEDOUT, "Connect call failed"), False),
            ("Windows timeout", OSError("[WinError 121] The semaphore"), False),
            (
                "two timeouts",
                OSError(
                    f"Multiple: {TimeoutError(errno.ETIMEDOUT, 'a')}, [Errno 101] b"
                ),
                False,
            ),
            ("refused", ConnectionRefusedError(111, "Connect call failed"), True),
        ]:
            with self.subTest(name):
                error = NetworkError("no connection")
                error.__cause__ = aiohttp.ClientConnectorError(key, os_error)
                self.assertEqual(connection_was_never_made(error), never_made)

    async def test_15_a_refused_certificate_was_never_a_connection(self):
        error = NetworkError("no connection")
        error.__cause__ = aiohttp.ClientConnectorCertificateError(
            mock_connection_key(), ssl.CertificateError("expired")
        )

        self.assertTrue(connection_was_never_made(error))

    async def test_15_create_without_a_listener_is_retried(self):
        client = self.new_client(base_url=unused_url())

        with self.assertRaises(NetworkError) as caught:
            await self.create(client)

        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertEqual(self.wait.seconds, BACKOFF)

    async def test_15_create_is_retried_when_the_server_stops_after_the_lookups(self):
        lookups = await LookupsOnly.start()
        client = self.new_client(base_url=lookups.base_url)

        with self.assertRaises(NetworkError):
            await self.create(client)

        self.assertEqual(lookups.answers, [])
        self.assertEqual(self.wait.seconds, BACKOFF)

    async def test_16_create_is_sent_again_after_a_429(self):
        self.script(too_many_requests({}), json_answer(TRANSACTION, 201))

        created = await self.create()

        self.assertEqual(created.id, TRANSACTION_ID)
        self.assertEqual(self.wait.seconds, [1])
        first, second = self.posts
        self.assertEqual(first.body, second.body)

    async def test_16_create_raises_the_api_error_when_nothing_was_created(self):
        for status in (302, 403):
            with self.subTest(status), self.assertRaises(ApiError) as caught:
                self.script(Answer(status, headers={"Location": "/api/currencies"}))
                await self.create()

            self.assertEqual(caught.exception.status, status)

        self.assertEqual(len(self.posts), 2)

    async def test_a_broken_2xx_is_a_network_error_and_is_retried(self):
        self.script(BrokenBody(200), json_answer([CURRENCY]))

        self.assertEqual(len(await self.client.list_currencies()), 1)
        self.assertEqual(self.wait.seconds, [1])

    async def test_a_cancel_ends_a_wait_between_retries(self):
        self.script(SERVER_ERROR)

        await self.run_until_wait(1, self.client.list_currencies())

        self.assertEqual(len(self.api.requests), 1)

    async def test_a_cancelled_call_is_not_a_discoin_error(self):
        self.script(NoAnswer())
        call = asyncio.create_task(self.create())

        while not self.posts:
            await asyncio.sleep(0.01)

        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call


def mock_connection_key():
    return aiohttp.client_reqrep.ConnectionKey(
        "discoin.dev", 443, True, True, None, None, None
    )


if __name__ == "__main__":
    main()
