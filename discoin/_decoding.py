from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, TypeVar

from .errors import InvalidDataError
from .models import (
    Currency,
    CurrencyLabel,
    EventTransaction,
    Transaction,
    TransactionEvent,
    Trigger,
    UndoneTransaction,
)

T = TypeVar("T")

TIMESTAMP = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?Z"
)


def parse_json(text: bytes | str) -> Any:
    try:
        return json.loads(text, parse_float=Decimal, parse_constant=_refuse_constant)
    except ValueError as error:
        raise InvalidDataError("The data is not JSON") from error


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def decode_list(value: Any, decode: Callable[[Any], T]) -> list[T]:
    return [decode(item) for item in as_list(value)]


def as_list(value: Any) -> list[Any]:
    if type(value) is not list:
        raise InvalidDataError("The data is not a list")

    return value


def as_object(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        raise InvalidDataError("The data is not a JSON object")

    return value


def read(data: dict[str, Any], name: str, *types: type) -> Any:
    if name not in data:
        raise InvalidDataError(f'The field "{name}" is missing')

    value = data[name]
    # Not isinstance: a JSON true is a bool, which Python also counts as an int.
    if type(value) not in types:
        raise InvalidDataError(f'The field "{name}" has the wrong type')

    return value


def read_string(data: dict[str, Any], name: str) -> str:
    return read(data, name, str)


def read_optional_string(data: dict[str, Any], name: str) -> str | None:
    if data.get(name) is None:
        return None

    return read_string(data, name)


def read_money(data: dict[str, Any], name: str) -> Decimal:
    return Decimal(read(data, name, int, Decimal))


def read_optional_money(data: dict[str, Any], name: str) -> Decimal | None:
    if data.get(name) is None:
        return None

    return read_money(data, name)


def decode_currency(value: Any) -> Currency:
    data = as_object(value)

    return Currency(
        id=read_string(data, "id"),
        abbreviation=read_string(data, "abbreviation"),
        name=read_string(data, "name"),
        reserve=read_money(data, "reserve"),
        active=read(data, "active", bool),
        change_24h=float(read(data, "change24h", int, Decimal)),
        value_history=_read_floats(data, "valueHistory"),
    )


def decode_transaction(value: Any) -> Transaction:
    return Transaction(**_read_labelled_transaction_fields(as_object(value)))


def decode_undone_transaction(value: Any) -> UndoneTransaction:
    data = as_object(value)

    return UndoneTransaction(
        **_read_labelled_transaction_fields(data),
        action=read_string(data, "action"),
    )


def decode_event(value: Any) -> TransactionEvent:
    data = as_object(value)

    return TransactionEvent(
        id=read(data, "id", int),
        attempt=read(data, "attempt", int),
        event=read_string(data, "event"),
        test=read(data, "test", bool),
        transaction=EventTransaction(
            **_read_transaction_fields(read(data, "transaction", dict))
        ),
        triggered_by=_read_trigger(data),
    )


def _read_labelled_transaction_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {
        **_read_transaction_fields(data),
        "from_currency": _decode_currency_label(read(data, "fromCurrency", dict)),
        "to_currency": _decode_currency_label(read(data, "toCurrency", dict)),
    }


def _read_transaction_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": read_string(data, "id"),
        "user_id": read_string(data, "userId"),
        "from_currency_id": read_string(data, "fromCurrencyId"),
        "to_currency_id": read_string(data, "toCurrencyId"),
        "amount": read_money(data, "amount"),
        "payout": read_money(data, "payout"),
        "status": read_string(data, "status"),
        "submitted_at": _decode_timestamp(read_string(data, "submittedAt")),
        "handled_at": _read_handled_at(data),
    }


def _read_handled_at(data: dict[str, Any]) -> datetime | None:
    handled_at = read(data, "handledAt", str, type(None))
    if handled_at is None:
        return None

    return _decode_timestamp(handled_at)


def _decode_currency_label(data: dict[str, Any]) -> CurrencyLabel:
    return CurrencyLabel(
        abbreviation=read_string(data, "abbreviation"),
        name=read_string(data, "name"),
        removed=read(data, "removed", bool),
    )


def _read_trigger(event: dict[str, Any]) -> Trigger | None:
    if event.get("triggeredBy") is None:
        return None

    data = read(event, "triggeredBy", dict)

    return Trigger(
        kind=read_string(data, "kind"), bot_id=read_optional_string(data, "botId")
    )


def _read_floats(data: dict[str, Any], name: str) -> tuple[float, ...]:
    numbers = read(data, name, list)
    if any(type(number) not in (int, Decimal) for number in numbers):
        raise InvalidDataError(f'The field "{name}" has an item that is not a number')

    return tuple(float(number) for number in numbers)


def _decode_timestamp(text: str) -> datetime:
    match = TIMESTAMP.fullmatch(text)
    if match is None:
        raise InvalidDataError(f"{text!r} is not a timestamp in UTC")

    seconds, fraction = match.groups(default="")
    microseconds = fraction[:6].ljust(6, "0")

    try:
        return datetime.fromisoformat(f"{seconds}.{microseconds}+00:00")
    except ValueError as error:
        raise InvalidDataError(f"{text!r} is not a date that exists") from error
