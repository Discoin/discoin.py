from __future__ import annotations

import asyncio
import errno
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

import aiohttp

from . import _waiting
from ._decoding import (
    as_object,
    parse_json,
    read_optional_money,
    read_optional_string,
    read_string,
)
from .config import VERSION
from .errors import ApiError, InvalidDataError, NetworkError

LONGEST_BACKOFF_SECONDS = 30
TOO_MANY_REQUESTS = 429
SERVER_ERRORS_START = 500
CONNECT_TIMEOUT_MARKS = (
    f"[Errno {errno.ETIMEDOUT}]",
    "[WinError 10060]",
    "[WinError 121]",
)

BodyReader = Callable[[aiohttp.ClientResponse], Awaitable[bytes]]

logger = logging.getLogger("discoin")


def is_worth_retrying(error: ApiError | NetworkError) -> bool:
    if isinstance(error, NetworkError):
        return True

    return error.status == TOO_MANY_REQUESTS or error.status >= SERVER_ERRORS_START


def was_never_processed(error: ApiError | NetworkError) -> bool:
    if isinstance(error, NetworkError):
        return connection_was_never_made(error)

    return error.status == TOO_MANY_REQUESTS


def connection_was_never_made(error: NetworkError) -> bool:
    cause = error.__cause__
    # Apart from the other connection errors: older versions of aiohttp give this one no os_error.
    if isinstance(cause, aiohttp.ClientConnectorCertificateError):
        return True

    return isinstance(cause, aiohttp.ClientConnectorError) and not _timed_out(cause)


def _timed_out(error: aiohttp.ClientConnectorError) -> bool:
    # The text and not the type: aiohttp joins the errors of a host with several addresses into the text of one plain OSError.
    return any(mark in str(error.os_error) for mark in CONNECT_TIMEOUT_MARKS)


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: Mapping[str, object] = field(default_factory=dict)
    body: str | None = None
    needs_token: bool = True
    can_repeat_after: Callable[[ApiError | NetworkError], bool] = is_worth_retrying

    @property
    def target(self) -> str:
        given = {name: value for name, value in self.query.items() if value is not None}
        if not given:
            return self.path

        return f"{self.path}?{urlencode(given, quote_via=quote)}"


def path_value(value: object) -> str:
    text = str(value)
    if text in ("", ".", ".."):
        raise ValueError(f"{text!r} can't be used in the path of a request")

    return quote(text, safe="")


@dataclass(frozen=True)
class TransportOptions:
    token: str = field(repr=False)
    base_url: str
    timeout_seconds: float
    max_retries: int


class Transport:
    def __init__(self, options: TransportOptions) -> None:
        self._options = options
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def send(self, request: Request) -> None:
        await self._with_retries(request, _ignore_body)

    async def fetch(self, request: Request) -> bytes:
        return await self._with_retries(request, aiohttp.ClientResponse.read)

    async def open_socket(self, path: str) -> aiohttp.ClientWebSocketResponse:
        return await self._open_session().ws_connect(
            self._options.base_url + path,
            headers=self._headers(Request("GET", path)),
            autoping=False,
        )

    async def _with_retries(self, request: Request, read_body: BodyReader) -> bytes:
        retries = 0
        while True:
            try:
                return await self._attempt(request, read_body)
            except (ApiError, NetworkError) as error:
                is_last = retries == self._options.max_retries
                if is_last or not request.can_repeat_after(error):
                    raise

                retries += 1
                seconds = _seconds_before_retry(retries, error)
                logger.warning(
                    "%s %s failed: %s. Retrying in %s seconds",
                    request.method,
                    request.path,
                    error,
                    seconds,
                )

            await _waiting.wait(seconds)

    async def _attempt(self, request: Request, read_body: BodyReader) -> bytes:
        try:
            async with self._open_session().request(
                request.method,
                self._options.base_url + request.target,
                data=None if request.body is None else request.body.encode(),
                headers=self._headers(request),
                allow_redirects=False,
            ) as response:
                if not 200 <= response.status < 300:
                    raise await _read_api_error(response)

                return await read_body(response)
        except asyncio.TimeoutError as error:
            limit = self._options.timeout_seconds
            raise NetworkError(f"No full answer within {limit} seconds") from error
        except aiohttp.ClientError as error:
            raise NetworkError(str(error) or type(error).__name__) from error

    def _open_session(self) -> aiohttp.ClientSession:
        # Not in the constructor: aiohttp needs a running event loop, and bots create their client before they start one.
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._options.timeout_seconds),
                # aiohttp gives a POST without a body a Content-Type otherwise.
                skip_auto_headers=("Content-Type",),
            )

        return self._session

    def _headers(self, request: Request) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": f"discoin-python/{VERSION}",
        }
        if request.needs_token:
            headers["Authorization"] = f"Bearer {self._options.token}"

        if request.body is not None:
            headers["Content-Type"] = "application/json"

        return headers


async def _ignore_body(_: aiohttp.ClientResponse) -> bytes:
    return b""


def _seconds_before_retry(retry: int, error: ApiError | NetworkError) -> int:
    if (
        isinstance(error, ApiError)
        and error.status == TOO_MANY_REQUESTS
        and error.retry_after is not None
    ):
        return error.retry_after

    return backoff_seconds(retry)


def backoff_seconds(attempt: int) -> int:
    return min(2 ** (attempt - 1), LONGEST_BACKOFF_SECONDS)


async def _read_api_error(response: aiohttp.ClientResponse) -> ApiError:
    retry_after = _whole_number(response.headers.get("Retry-After", ""))

    try:
        data = as_object(parse_json(await response.read()))

        return ApiError(
            status=response.status,
            message=read_string(data, "message"),
            field=read_optional_string(data, "field"),
            max_amount=read_optional_money(data, "maxAmount"),
            retry_after=retry_after,
        )
    except (InvalidDataError, aiohttp.ClientError, asyncio.TimeoutError):
        return ApiError(
            status=response.status,
            message=f"HTTP {response.status}",
            retry_after=retry_after,
        )


def _whole_number(text: str) -> int | None:
    if re.fullmatch("[0-9]+", text) is None:
        return None

    return int(text)
