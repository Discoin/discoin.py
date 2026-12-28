from __future__ import annotations

import json
import logging
import re
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ._api import Api, currency_request
from ._decoding import (
    as_object,
    decode_currency,
    decode_list,
    decode_transaction,
    decode_undone_transaction,
    read_money,
)
from ._runner import Runner
from ._transport import (
    SERVER_ERRORS_START,
    Request,
    Transport,
    TransportOptions,
    connection_was_never_made,
    path_value,
    was_never_processed,
)
from .constants import TransactionStatus
from .errors import ApiError, DiscoinError, NetworkError, OutcomeUnknownError
from .models import Currency, EventTransaction, Transaction, UndoneTransaction

if TYPE_CHECKING:
    from typing_extensions import Self

DEFAULT_BASE_URL = "https://discoin.dev/api"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_MAX_RETRIES = 5
TEST_TOKEN_PREFIX = "dsc_test_"
LARGEST_EXPONENT = 100
REQUIRED_METHODS = ("on_transaction_received", "on_transaction_undone")

logger = logging.getLogger("discoin")


class DiscoinClient:
    """
    A client of the Discoin API for one bot. It is safe to use from many tasks at once

    A bot makes its own class from it, overrides `on_transaction_received` and `on_transaction_undone`, and calls `run`. Everything but `run` works without overriding anything

    Close it with `close`, or use it with ``async with``. To cancel a method, cancel its task

    Every method except `create_transaction` is sent again after a `NetworkError`, a 5xx or a 429. The waits are 1, 2, 4, 8 and 16 seconds, and never more than 30.
    A 429 with a ``Retry-After`` header waits as long as it says. After ``max_retries`` retries, the last error is raised. Each retry is logged as a warning by the ``discoin`` logger
    """

    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        live_feed: bool = True,
    ) -> None:
        """
        Create a client. It connects on its first request

        :param token: (``str``) The API token or the test token of the bot. A test token starts with ``dsc_test_``, and creating a client with one logs a warning
        :param base_url: (``str``) (Optional) Where the API is. Default is ``https://discoin.dev/api``
        :param timeout_seconds: (``float``) (Optional) The limit for one attempt of a request, from connecting to the last byte of the answer, and for opening the live feed. Default is 30
        :param max_retries: (``int``) (Optional) How many times a failed request is sent again. 0 turns retries off. Default is 5
        :param live_feed: (``bool``) (Optional) Whether this client handles the transactions of the bot. Default is ``True``. Turn it off when something else handles them, and this client only creates transactions

        :raises ValueError: The token is empty or has a character outside visible ASCII, ``base_url`` is not an http or https URL, or a number is out of range
        """
        _check_token(token)
        _check_base_url(base_url)

        if not timeout_seconds > 0:
            raise ValueError("timeout_seconds must be above 0")

        if max_retries < 0:
            raise ValueError("max_retries must be 0 or more")

        transport = Transport(
            TransportOptions(
                token=token,
                base_url=base_url.removesuffix("/"),
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
        )
        # Two underscores, so that a bot's own class can't replace these by accident.
        self.__api = Api(transport)
        self.__live_feed = live_feed
        uses_test_token = token.startswith(TEST_TOKEN_PREFIX)
        self.__runner = Runner(self, transport, uses_test_token)

        if uses_test_token:
            logger.warning(
                "This client uses a Discoin test token. Its transactions are simulated and no coins move."
            )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        """
        Close the connections of the client. It can't be used afterwards
        """
        await self.__api.close()

    async def list_currencies(self) -> list[Currency]:
        """
        List the currencies of the exchange, only the active ones

        :return: ``list`` of `Currency`
        """
        answer = await self.__api.fetch(
            Request("GET", "/currencies", needs_token=False)
        )

        return decode_list(answer, decode_currency)

    async def get_currency(self, abbreviation: str) -> Currency:
        """
        Get one currency by its abbreviation

        :param abbreviation: (``str``) The abbreviation, in any case

        :return: `Currency`

        :raises ApiError: 404 when no active currency has that abbreviation
        :raises ValueError: An abbreviation is empty, ``.`` or ``..``. A bot that passes on what a user typed handles this error too
        """
        return decode_currency(await self.__api.fetch(currency_request(abbreviation)))

    async def get_quote(
        self, from_currency: str, to_currency: str, amount: Decimal
    ) -> Decimal:
        """
        Ask what a conversion would pay right now. The rate moves with every trade, so the real payout can differ

        :param from_currency: (``str``) The abbreviation of the currency to convert from, in any case
        :param to_currency: (``str``) The abbreviation of the currency to convert to, in any case
        :param amount: (``Decimal``) The coins to convert

        :return: ``Decimal``, the coins it would pay in the "to" currency

        :raises ApiError: 404 when no active currency has that abbreviation
        :raises ValueError: An abbreviation is empty, ``.`` or ``..``, or the amount has more than 100 zeros, like ``1E-999``. A bot that passes on what a user typed handles this error too
        :raises TypeError: The amount is not a ``Decimal``
        """
        plain_amount = _plain_decimal(amount)
        from_id, to_id = await self.__api.find_ids(from_currency, to_currency)
        query = {
            "fromCurrencyId": from_id,
            "toCurrencyId": to_id,
            "amount": plain_amount,
        }
        answer = await self.__api.fetch(
            Request("GET", "/quote", query=query, needs_token=False)
        )

        return read_money(as_object(answer), "payout")

    async def create_transaction(
        self,
        *,
        user_id: str,
        from_currency: str,
        to_currency: str,
        amount: Decimal,
    ) -> Transaction:
        """
        Convert coins of a user. Take the coins from the user first

        The API can't recognize a repeated request, so this one is only sent again after a 429, or when the connection was never made.

        ============================================  ==========================================================
        Error                                         What to do
        ============================================  ==========================================================
        `ApiError`, `NetworkError`, a bad argument    Nothing was created. Give the coins back
        `OutcomeUnknownError`                         It may exist. Keep the coins and don't send it again
        ============================================  ==========================================================

        Don't cancel it: a call that is cancelled after it was sent may still have created the transaction, so treat it like an `OutcomeUnknownError`

        :param user_id: (``str``) The Discord ID of the user
        :param from_currency: (``str``) The abbreviation of the currency to convert from, in any case. It must be one of the bot's own currencies
        :param to_currency: (``str``) The abbreviation of the currency to convert to, in any case
        :param amount: (``Decimal``) The coins to convert. Above 0, at most 1,000,000,000, with at most 2 decimals

        :return: `Transaction`, which is Pending

        :raises ApiError: 404 when no active currency has that abbreviation
        :raises ValueError: An abbreviation is empty, ``.`` or ``..``, or the amount has more than 100 zeros, like ``1E-999``. A bot that passes on what a user typed handles this error too
        :raises TypeError: The amount is not a ``Decimal``
        :raises OutcomeUnknownError: It isn't known whether the transaction was created
        """
        plain_amount = _plain_decimal(amount)
        from_id, to_id = await self.__api.find_ids(from_currency, to_currency)
        request = Request(
            "POST",
            "/transactions",
            body=json.dumps(
                {
                    "userId": user_id,
                    "fromCurrencyId": from_id,
                    "toCurrencyId": to_id,
                    "amount": plain_amount,
                }
            ),
            can_repeat_after=was_never_processed,
        )

        try:
            return decode_transaction(await self.__api.fetch(request))
        except DiscoinError as error:
            if _nothing_was_created(error):
                raise

            raise OutcomeUnknownError(
                f"The transaction may have been created: {error}"
            ) from error

    async def get_transaction(self, id: str) -> Transaction:
        """
        Get one transaction that the bot sent or received, in any status. It is for showing a user what became of theirs, and ``user_id`` says whose it is

        Don't move coins because of its answer. That happens in `on_transaction_received` and `on_transaction_undone`. With a test token, only the bot's own test transactions exist

        :param id: (``str``) The ID of the transaction

        :return: `Transaction`

        :raises ApiError: 403 when it belongs to other bots, 404 when it doesn't exist, 400 when it is not an ID
        :raises ValueError: The ID is empty, ``.`` or ``..``. A bot that passes on what a user typed handles this error too
        """
        request = Request("GET", f"/transactions/{path_value(id)}")

        return decode_transaction(await self.__api.fetch(request))

    async def list_pending_transactions(
        self, currency: str | None = None
    ) -> list[Transaction]:
        """
        List the transactions into the bot's currencies that wait for it, oldest first. All of them, without pages

        `run` does this by itself. It is here for bots that need something else

        :param currency: (``str``) (Optional) The abbreviation of one of the bot's currencies, in any case. Only the ones into it

        :return: ``list`` of `Transaction`

        :raises ApiError: 404 when no active currency has that abbreviation
        :raises ValueError: An abbreviation is empty, ``.`` or ``..``. A bot that passes on what a user typed handles this error too
        """
        values = await self.__api.pending_values(currency)

        return decode_list(values, decode_transaction)

    async def complete_transaction(self, id: str) -> Transaction:
        """
        Mark a transaction Completed, after paying the user. Only for a Pending transaction into one of the bot's currencies

        `run` does this by itself. It is here for bots that need something else

        :param id: (``str``) The ID of the transaction

        :return: `Transaction`

        :raises ApiError: 400 when it is no longer Pending. That can also happen when the answer of a first try was lost
        """
        return await self.__api.settle(id, TransactionStatus.COMPLETED)

    async def refund_transaction(self, id: str) -> Transaction:
        """
        Mark a transaction Refunded, when the bot can't pay the user. Only for a Pending transaction into one of the bot's currencies

        `run` does this by itself. It is here for bots that need something else

        :param id: (``str``) The ID of the transaction

        :return: `Transaction`

        :raises ApiError: 400 when it is no longer Pending. That can also happen when the answer of a first try was lost
        """
        return await self.__api.settle(id, TransactionStatus.REFUNDED)

    async def list_undone_transactions(
        self, currency: str | None = None, limit: int | None = None
    ) -> list[UndoneTransaction]:
        """
        List the Refunded, Cancelled and Reversed transactions the bot has not marked handled, on both sides, oldest undone first

        Give coins back and take them back from this list, not from events, and only as ``action`` says.
        An entry stays on the list until it is marked with `mark_transaction_handled`, so there are no pages

        `run` does this by itself. It is here for bots that need something else

        :param currency: (``str``) (Optional) The abbreviation of one of the bot's currencies, in any case. Only the ones where it is the bot's side. The ones of an inactive or removed currency only show without it
        :param limit: (``int``) (Optional) The most to return, 1 to 100. The API uses 50 without one

        :return: ``list`` of `UndoneTransaction`

        :raises ApiError: 404 when no active currency has that abbreviation
        :raises ValueError: An abbreviation is empty, ``.`` or ``..``. A bot that passes on what a user typed handles this error too
        """
        values = await self.__api.undone_values(limit, currency)

        return decode_list(values, decode_undone_transaction)

    async def mark_transaction_handled(self, id: str, action: str) -> None:
        """
        Take one entry off the list of `list_undone_transactions`, after the bot moved its coins. Safe to repeat

        `run` does this by itself. It is here for bots that need something else

        :param id: (``str``) The ID of the transaction
        :param action: (``str``) The ``action`` of the entry, one of `UndoneAction`

        :raises ApiError: 400 when the bot doesn't have that action for the transaction
        """
        await self.__api.mark_handled(id, action)

    async def run(self) -> None:
        """
        Handle the transactions of the bot until the task is cancelled. Override `on_transaction_received` and `on_transaction_undone` first, and call it once per bot, in a task of its own

        It opens the live feed: one connection, down which Discoin sends each event the moment it happens. It hands over the transactions that wait for the bot and the ones that were undone, and tells Discoin what the bot did with each. It looks for them each time it connects, and when an event says that something happened. So a bot that was offline catches up by itself. When the connection breaks, it logs a warning and connects again.

        Errors of the bot's methods and failed requests are logged by the ``discoin`` logger and tried again. When the task is cancelled while a method of the bot runs, that method finishes and Discoin is told about it first

        Let only one thing handle the transactions of a bot, or users get paid twice. So with ``live_feed=False``, it returns at once and does nothing. When the owner has set a URL for the events on the Bot owner page, the live feed is closed for this bot. It then logs one warning and returns, without touching a transaction

        :raises NotImplementedError: `on_transaction_received` or `on_transaction_undone` is not overridden
        :raises ApiError: Discoin refused a request in a way that waiting doesn't fix, like a 401 when the token is wrong
        """
        if not self.__live_feed:
            return

        self.__check_overrides()

        await self.__runner.run()

    async def on_transaction_received(self, transaction: Transaction) -> str:
        """
        Override this: a user converted into one of the bot's currencies. Give them ``transaction.payout`` coins

        The same transaction can come more than once, for example when the bot stopped between paying and answering. Save its ID together with the coins, and check it first.
        When it raises, or returns anything else, the error is logged and the transaction comes again after about a minute

        :param transaction: (`Transaction`) The transaction, which is Pending

        :return: ``TransactionStatus.COMPLETED`` when the user was paid, or ``TransactionStatus.REFUNDED`` when the bot turns it down
        """
        raise NotImplementedError

    async def on_transaction_undone(self, transaction: UndoneTransaction) -> None:
        """
        Override this: a transaction on either side was Refunded, Cancelled or Reversed. ``transaction.action`` says what to do, see `UndoneAction`: give ``transaction.amount`` back, or take ``transaction.payout`` back if the bot paid it. A bot that runs both currencies is called once for each action

        The same transaction can come more than once. Save its ID and its action together with the coins, and check both first: with the ID alone, the second action of a transaction would be skipped. When it returns, the action is marked handled and doesn't come again. When it raises, the error is logged and the transaction comes again after about a minute.
        Raise only when trying again can help. Discoin lists the oldest 100 and has no pages, so a transaction that always raises stays at the front. If the bot can never deal with one, log it and return

        :param transaction: (`UndoneTransaction`) The transaction, with its new status and what the bot has to do
        """
        raise NotImplementedError

    async def on_transaction_paid(self, transaction: EventTransaction) -> None:
        """
        Override this if you like: the other bot paid the user of a transaction this bot sent. It is good for a message to the user, and moves no coins

        It does nothing if not overridden. When it raises, the error is logged and the transaction comes again after about a minute

        :param transaction: (`EventTransaction`) The transaction, without the labels of its currencies
        """

    def __check_overrides(self) -> None:
        missing = [
            name
            for name in REQUIRED_METHODS
            if getattr(type(self), name) is getattr(DiscoinClient, name)
        ]
        if missing:
            raise NotImplementedError(
                f"Override {' and '.join(missing)} in a class made from DiscoinClient to use run"
            )


def _check_token(token: str) -> None:
    if re.fullmatch(r"[\x21-\x7e]+", token) is None:
        raise ValueError(
            "token must not be empty, and must only have visible ASCII characters, without spaces or line breaks"
        )


def _check_base_url(base_url: str) -> None:
    parts = urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("base_url must be an http or https URL")


def _plain_decimal(amount: Decimal) -> str:
    if not isinstance(amount, Decimal):
        raise TypeError(f"amount must be a Decimal, not {type(amount).__name__}")

    # The API can't refuse these: 1e-999999999 fills a gigabyte with zeros before it is sent.
    if abs(amount.adjusted()) > LARGEST_EXPONENT:
        raise ValueError(f"amount must not have more than {LARGEST_EXPONENT} zeros")

    return format(amount, "f")


def _nothing_was_created(error: DiscoinError) -> bool:
    if isinstance(error, NetworkError):
        return connection_was_never_made(error)

    return isinstance(error, ApiError) and error.status < SERVER_ERRORS_START
