from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Currency:
    """
    A currency of the exchange

    :ivar id: (``str``) The ID of the currency, a UUID
    :ivar abbreviation: (``str``) 3 or 4 capital letters, like ``OAT``
    :ivar name: (``str``) The name, like ``Oats``
    :ivar reserve: (``Decimal``) The coins in the exchange. More coins means a lower value
    :ivar active: (``bool``) Always ``True`` in the public list
    :ivar change_24h: (``float``) The change in value over 24 hours, as a ratio: ``0.0213`` is up 2.13%
    :ivar value_history: (``tuple[float, ...]``) One value a day for the last 7 days, oldest first. The last item is the value now. At most 8 items, and fewer for a new currency
    """

    id: str
    abbreviation: str
    name: str
    reserve: Decimal
    active: bool
    change_24h: float
    value_history: tuple[float, ...]


@dataclass(frozen=True)
class CurrencyLabel:
    """
    What to call a currency of a transaction

    :ivar abbreviation: (``str``) The abbreviation of the currency
    :ivar name: (``str``) The name of the currency
    :ivar removed: (``bool``) ``True`` when the currency was removed. Its abbreviation may now belong to another currency, so show the name
    """

    abbreviation: str
    name: str
    removed: bool


@dataclass(frozen=True)
class EventTransaction:
    """
    The transaction of an event: a copy from the moment the event was written, so its status can be out of date

    :ivar id: (``str``) The ID of the transaction, a UUID. Also the user's receipt
    :ivar user_id: (``str``) The Discord ID of the user
    :ivar from_currency_id: (``str``) The ID of the currency it comes from
    :ivar to_currency_id: (``str``) The ID of the currency it goes to
    :ivar amount: (``Decimal``) The coins sent, in the "from" currency
    :ivar payout: (``Decimal``) The coins to pay, in the "to" currency
    :ivar status: (``str``) One of `TransactionStatus`, or a value the API added later
    :ivar submitted_at: (``datetime``) When it was created, in UTC
    :ivar handled_at: (``datetime | None``) When it left Pending, in UTC. ``None`` while Pending
    """

    id: str
    user_id: str
    from_currency_id: str
    to_currency_id: str
    amount: Decimal
    payout: Decimal
    status: str
    submitted_at: datetime
    handled_at: datetime | None


@dataclass(frozen=True)
class Transaction(EventTransaction):
    """
    A conversion of one currency into another, for one Discord user

    :ivar id: (``str``) The ID of the transaction, a UUID. Also the user's receipt
    :ivar user_id: (``str``) The Discord ID of the user
    :ivar from_currency_id: (``str``) The ID of the currency it comes from
    :ivar to_currency_id: (``str``) The ID of the currency it goes to
    :ivar from_currency: (`CurrencyLabel`) What to call the currency it comes from
    :ivar to_currency: (`CurrencyLabel`) What to call the currency it goes to
    :ivar amount: (``Decimal``) The coins sent, in the "from" currency
    :ivar payout: (``Decimal``) The coins to pay, in the "to" currency
    :ivar status: (``str``) One of `TransactionStatus`, or a value the API added later
    :ivar submitted_at: (``datetime``) When it was created, in UTC
    :ivar handled_at: (``datetime | None``) When it left Pending, in UTC. ``None`` while Pending
    """

    from_currency: CurrencyLabel
    to_currency: CurrencyLabel


@dataclass(frozen=True)
class UndoneTransaction(Transaction):
    """
    A transaction that was Refunded, Cancelled or Reversed: everything a `Transaction` has, and one thing the bot still has to do

    A bot that runs both currencies gets the transaction twice, once for each action. Both have the same ``id``, so only ``id`` and ``action`` together tell them apart

    :ivar action: (``str``) One of `UndoneAction`: give ``amount`` back to the user, or take ``payout`` back if the bot paid it
    """

    action: str


@dataclass(frozen=True)
class Trigger:
    """
    Who caused an event by blocking the user

    :ivar kind: (``str``) One of `TriggerKind`, or a value the API added later
    :ivar bot_id: (``str | None``) The ID of the bot whose owner blocked the user
    """

    kind: str
    bot_id: str | None


@dataclass(frozen=True)
class TransactionEvent:
    """
    Something that happened to a transaction into or out of one of the bot's currencies

    :ivar id: (``int``) The ID of the event in the feed
    :ivar attempt: (``int``) How many times the feed has handed this event out, starting at 1
    :ivar event: (``str``) One of `EventName`, or a value the API added later
    :ivar test: (``bool``) ``True`` only for the Test button on the Bot owner page. Never pay a test event
    :ivar transaction: (`EventTransaction`) The transaction from the moment the event was written
    :ivar triggered_by: (`Trigger` | ``None``) Who caused it, when it was caused by a block
    """

    id: int
    attempt: int
    event: str
    test: bool
    transaction: EventTransaction
    triggered_by: Trigger | None
