from __future__ import annotations

import json
from typing import Any

from ._decoding import (
    as_list,
    decode_currency,
    decode_transaction,
    parse_json,
)
from ._transport import Request, Transport, path_value
from .models import Transaction


class Api:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    async def close(self) -> None:
        await self._transport.close()

    async def fetch(self, request: Request) -> Any:
        return parse_json(await self._transport.fetch(request))

    async def send(self, request: Request) -> None:
        await self._transport.send(request)

    # Asks the API on every call: an owner can rename a currency and another one can take the old
    # abbreviation, so a kept ID could send coins to the wrong currency.
    async def find_ids(self, *abbreviations: str) -> list[str]:
        requests = [currency_request(abbreviation) for abbreviation in abbreviations]

        return [decode_currency(await self.fetch(request)).id for request in requests]

    async def pending_values(self, currency: str | None = None) -> list[Any]:
        query = {"currencyId": await self._find_optional_id(currency)}

        return as_list(
            await self.fetch(Request("GET", "/transactions/pending", query=query))
        )

    async def undone_values(
        self, limit: int | None, currency: str | None = None
    ) -> list[Any]:
        query = {"currencyId": await self._find_optional_id(currency), "limit": limit}

        return as_list(
            await self.fetch(Request("GET", "/transactions/undone", query=query))
        )

    async def settle(self, transaction_id: str, status: str) -> Transaction:
        answer = await self.fetch(
            Request(
                "PATCH",
                f"/transactions/{path_value(transaction_id)}",
                body=json.dumps({"status": status}),
            )
        )

        return decode_transaction(answer)

    async def mark_handled(self, transaction_id: str, action: str) -> None:
        await self.send(
            Request(
                "PUT",
                f"/transactions/{path_value(transaction_id)}/handled",
                query={"action": action},
            )
        )

    async def report(self, event_id: int, handled: bool) -> None:
        await self.send(
            Request(
                "POST",
                f"/events/{path_value(event_id)}/result",
                body=json.dumps({"handled": handled}),
            )
        )

    async def _find_optional_id(self, abbreviation: str | None) -> str | None:
        if abbreviation is None:
            return None

        [currency_id] = await self.find_ids(abbreviation)

        return currency_id


def currency_request(abbreviation: str) -> Request:
    path = f"/currencies/{path_value(abbreviation)}"

    return Request("GET", path, needs_token=False)
