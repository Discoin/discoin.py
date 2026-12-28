from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any, TypeVar

from . import _waiting
from ._api import Api
from ._decoding import decode_event, decode_transaction, decode_undone_transaction
from ._live_feed import LiveFeedClosed, LiveFeedInterrupted, open_live_feed
from ._transport import Transport, backoff_seconds, is_worth_retrying
from .constants import EventName, TransactionStatus
from .errors import ApiError, DiscoinError, InvalidDataError
from .models import Transaction, TransactionEvent, UndoneTransaction

if TYPE_CHECKING:
    from .client import DiscoinClient

T = TypeVar("T")

BATCH_SIZE = 100
SECONDS_BETWEEN_PASSES = 60
NO_LONGER_PENDING = 400
UNKNOWN_TRANSACTION = 404
LIVE_FEED_IS_OFF = (
    "The live feed is off: Discoin sends the events of this bot to the URL set on the Bot owner page, "
    "so this client handles no transactions. "
    "Remove that URL to use the live feed, "
    "or turn off the live_feed option to hide this warning."
)
EVENTS_ABOUT_THE_LISTS = (
    EventName.CREATED,
    EventName.CANCELLED,
    EventName.REVERSED,
    EventName.SENT_REFUNDED,
    EventName.SENT_CANCELLED,
    EventName.SENT_REVERSED,
)
# A stop never reaches the methods of the bot, so a CancelledError from one is its own.
BOT_ERRORS = (Exception, asyncio.CancelledError)

logger = logging.getLogger("discoin")


class Runner:
    def __init__(
        self, bot: DiscoinClient, transport: Transport, uses_test_token: bool
    ) -> None:
        self._bot = bot
        self._transport = transport
        self._api = Api(transport)
        self._uses_test_token = uses_test_token
        self._pass_is_due = True
        self._next_pass_at = math.inf
        self._failed_connections = 0

    async def run(self) -> None:
        self._failed_connections = 0

        while True:
            try:
                await self._follow_live_feed()
            except LiveFeedClosed:
                logger.warning(LIVE_FEED_IS_OFF)

                return
            except LiveFeedInterrupted as interruption:
                await self._wait_to_connect_again(interruption)

    async def _follow_live_feed(self) -> None:
        async with open_live_feed(self._transport) as feed:
            self._pass_is_due = True

            while True:
                # The first message comes before any list: only it proves that nothing else handles
                # the transactions of this bot. Reading the lists without it could pay users twice.
                events = await feed.next_events()
                self._failed_connections = 0
                await self._work_through(events)

    async def _wait_to_connect_again(self, interruption: LiveFeedInterrupted) -> None:
        seconds = interruption.wait_seconds
        if seconds is None:
            self._failed_connections += 1
            seconds = backoff_seconds(self._failed_connections)

        logger.warning(
            "The live feed was interrupted: %s. Connecting again in %s seconds",
            interruption,
            seconds,
        )
        await _waiting.wait(seconds)

    async def _work_through(self, events: list[Any]) -> None:
        for value in events:
            await _finish_despite_stop(self._serve(value))

        if self._pass_is_due or _waiting.now() >= self._next_pass_at:
            await self._make_pass()

    async def _make_pass(self) -> None:
        self._pass_is_due = False
        nothing_is_left = all(
            [
                await self._is_settled(self._settle_pending, "pending transactions"),
                await self._is_settled(self._settle_undone, "undone transactions"),
            ]
        )

        if nothing_is_left and not self._uses_test_token:
            self._next_pass_at = math.inf
        else:
            self._next_pass_at = _waiting.now() + SECONDS_BETWEEN_PASSES

    async def _is_settled(
        self, settle: Callable[[], Awaitable[bool]], source: str
    ) -> bool:
        try:
            return await settle()
        except DiscoinError as error:
            if isinstance(error, ApiError) and not is_worth_retrying(error):
                raise

            logger.error("The %s can't be read: %s", source, error)

            return False

    async def _handle(self, event: TransactionEvent) -> None:
        if event.test:
            await self._pass_test(event)
        elif event.event == EventName.SENT_COMPLETED:
            await self._bot.on_transaction_paid(event.transaction)
        elif event.event in EVENTS_ABOUT_THE_LISTS:
            self._pass_is_due = True

    async def _pass_test(self, event: TransactionEvent) -> None:
        if event.event != EventName.CREATED:
            return

        try:
            await self._api.settle(event.transaction.id, TransactionStatus.COMPLETED)
        except ApiError as error:
            # Marked before, or older than the 10 minutes a test lives.
            if error.status not in (NO_LONGER_PENDING, UNKNOWN_TRANSACTION):
                raise
        else:
            logger.info("Answered the test from the Bot owner page.")

    async def _settle_pending(self) -> bool:
        values = await self._api.pending_values()

        return all([await _finish_despite_stop(self._receive(v)) for v in values])

    async def _receive(self, value: Any) -> bool:
        try:
            transaction = decode_transaction(value)
        except InvalidDataError as error:
            logger.error("A pending transaction can't be read: %s", error)

            return False

        try:
            status = await self._ask_bot(transaction)
        except BOT_ERRORS:
            logger.exception("Transaction %s was not received", transaction.id)

            return False

        return await self._mark(transaction.id, status)

    async def _ask_bot(self, transaction: Transaction) -> str:
        status = await self._bot.on_transaction_received(transaction)
        if status not in (TransactionStatus.COMPLETED, TransactionStatus.REFUNDED):
            raise TypeError(
                f"on_transaction_received returned {status!r}, and not TransactionStatus.COMPLETED or TransactionStatus.REFUNDED"
            )

        return status

    async def _mark(self, transaction_id: str, status: str) -> bool:
        try:
            await self._api.settle(transaction_id, status)
        except DiscoinError as error:
            if isinstance(error, ApiError) and error.status == NO_LONGER_PENDING:
                return True

            logger.warning(
                "Transaction %s can't be marked %s: %s", transaction_id, status, error
            )

            return False

        return True

    async def _settle_undone(self) -> bool:
        while True:
            values = await self._api.undone_values(BATCH_SIZE)
            handled = [await _finish_despite_stop(self._undo(v)) for v in values]

            if not all(handled):
                return False

            if len(values) < BATCH_SIZE:
                return True

    async def _undo(self, value: Any) -> bool:
        try:
            transaction = decode_undone_transaction(value)
        except InvalidDataError as error:
            logger.error("An undone transaction can't be read: %s", error)

            return False

        try:
            await self._bot.on_transaction_undone(transaction)
        except BOT_ERRORS:
            logger.exception("Transaction %s was not undone", transaction.id)

            return False

        return await self._mark_handled(transaction)

    async def _mark_handled(self, transaction: UndoneTransaction) -> bool:
        try:
            await self._api.mark_handled(transaction.id, transaction.action)
        except DiscoinError as error:
            logger.warning(
                "Transaction %s can't be marked handled: %s", transaction.id, error
            )

            return False

        return True

    async def _serve(self, value: Any) -> None:
        event_id = _integer_id(value)
        handled = await self._is_handled(value, event_id)

        if event_id is not None:
            await self._report(event_id, handled)

    async def _is_handled(self, value: Any, event_id: int | None) -> bool:
        try:
            event = decode_event(value)
        except InvalidDataError as error:
            logger.error("Event %s can't be read: %s", event_id, error)

            return False

        try:
            await self._handle(event)
        except BOT_ERRORS:
            logger.exception(
                "Event %s of transaction %s was not handled",
                event_id,
                event.transaction.id,
            )

            return False

        return True

    async def _report(self, event_id: int, handled: bool) -> None:
        try:
            await self._api.report(event_id, handled)
        except DiscoinError as error:
            logger.warning("Event %s can't be reported: %s", event_id, error)


def _integer_id(value: Any) -> int | None:
    event_id = value.get("id") if type(value) is dict else None

    return event_id if type(event_id) is int else None


async def _finish_despite_stop(work: Coroutine[Any, Any, T]) -> T:
    task = asyncio.create_task(work)
    stop = None

    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as error:
            stop = error

    if stop is not None:
        raise stop

    return task.result()
