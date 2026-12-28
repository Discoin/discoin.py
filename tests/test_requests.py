import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from unittest import main

from fake_api import (
    CURRENCY,
    NO_CONTENT,
    OAT_ID,
    TKT_ID,
    TOKEN,
    TRANSACTION,
    TRANSACTION_ID,
    USER_ID,
    Answer,
    ApiTestCase,
    json_answer,
)

from discoin import ApiError
from discoin._decoding import (
    decode_currency,
    decode_transaction,
    decode_undone_transaction,
    parse_json,
)


@dataclass(frozen=True)
class Call:
    method: str
    arguments: dict
    route: str
    answer: Answer
    result: Any
    body: Any = None
    lookups: tuple = ()


def as_received(data):
    return parse_json(json.dumps(data).encode())


CURRENCY_MODEL = decode_currency(as_received(CURRENCY))
UNDONE_TRANSACTION = {**TRANSACTION, "action": "GiveBack"}
TRANSACTION_MODEL = decode_transaction(as_received(TRANSACTION))

PUBLIC_CALLS = [
    Call(
        "list_currencies",
        {},
        "GET /currencies",
        json_answer([CURRENCY]),
        [CURRENCY_MODEL],
    ),
    Call(
        "get_currency",
        {"abbreviation": "oat"},
        "GET /currencies/oat",
        json_answer(CURRENCY),
        CURRENCY_MODEL,
    ),
    Call(
        "get_quote",
        {
            "from_currency": "OAT",
            "to_currency": "TKT",
            "amount": Decimal("1.25E+3"),
        },
        f"GET /quote?fromCurrencyId={OAT_ID}&toCurrencyId={TKT_ID}&amount=1250",
        json_answer({"payout": 23.51}),
        Decimal("23.51"),
        lookups=("GET /currencies/OAT", "GET /currencies/TKT"),
    ),
]

TOKEN_CALLS = [
    Call(
        "create_transaction",
        {
            "user_id": USER_ID,
            "from_currency": "OAT",
            "to_currency": "TKT",
            "amount": Decimal("250.10"),
        },
        "POST /transactions",
        json_answer(TRANSACTION, 201),
        TRANSACTION_MODEL,
        {
            "userId": USER_ID,
            "fromCurrencyId": OAT_ID,
            "toCurrencyId": TKT_ID,
            "amount": "250.10",
        },
        lookups=("GET /currencies/OAT", "GET /currencies/TKT"),
    ),
    Call(
        "get_transaction",
        {"id": TRANSACTION_ID},
        f"GET /transactions/{TRANSACTION_ID}",
        json_answer(TRANSACTION),
        TRANSACTION_MODEL,
    ),
    Call(
        "list_pending_transactions",
        {"currency": "TKT"},
        f"GET /transactions/pending?currencyId={TKT_ID}",
        json_answer([TRANSACTION]),
        [TRANSACTION_MODEL],
        lookups=("GET /currencies/TKT",),
    ),
    Call(
        "complete_transaction",
        {"id": TRANSACTION_ID},
        f"PATCH /transactions/{TRANSACTION_ID}",
        json_answer(TRANSACTION),
        TRANSACTION_MODEL,
        {"status": "Completed"},
    ),
    Call(
        "refund_transaction",
        {"id": TRANSACTION_ID},
        f"PATCH /transactions/{TRANSACTION_ID}",
        json_answer(TRANSACTION),
        TRANSACTION_MODEL,
        {"status": "Refunded"},
    ),
    Call(
        "list_undone_transactions",
        {"currency": "oat", "limit": 7},
        f"GET /transactions/undone?currencyId={OAT_ID}&limit=7",
        json_answer([UNDONE_TRANSACTION]),
        [decode_undone_transaction(as_received(UNDONE_TRANSACTION))],
        lookups=("GET /currencies/oat",),
    ),
    Call(
        "mark_transaction_handled",
        {"id": TRANSACTION_ID, "action": "TakeBack"},
        f"PUT /transactions/{TRANSACTION_ID}/handled?action=TakeBack",
        NO_CONTENT,
        None,
    ),
]


class RequestTests(ApiTestCase):
    async def make(self, call):
        self.script(call.answer)
        self.api.requests.clear()
        result = await getattr(self.client, call.method)(**call.arguments)

        return result, self.api.requests[-1]

    async def test_01_each_method_sends_its_request_and_returns_its_value(self):
        for call in PUBLIC_CALLS + TOKEN_CALLS:
            with self.subTest(call.method, **call.arguments):
                result, request = await self.make(call)

                self.assertEqual(self.api.routes, [*call.lookups, call.route])
                self.assertEqual(result, call.result)
                self.assertEqual(request.headers["Accept"], "application/json")
                self.assertEqual(request.headers["User-Agent"], "discoin-python/5.0.0")

                if call.body is None:
                    self.assertEqual(request.body, b"")
                    self.assertNotIn("Content-Type", request.headers)
                else:
                    self.assertEqual(parse_json(request.body), call.body)
                    self.assertEqual(
                        request.headers["Content-Type"], "application/json"
                    )

    async def test_02_only_the_token_methods_send_the_token(self):
        for call in TOKEN_CALLS:
            with self.subTest(call.method):
                _, request = await self.make(call)
                self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")

        for call in PUBLIC_CALLS:
            with self.subTest(call.method):
                _, request = await self.make(call)
                self.assertNotIn("Authorization", request.headers)

    async def test_03_optional_parameters_not_given_are_not_in_the_query(self):
        self.script(json_answer([]), json_answer([]))

        await self.client.list_pending_transactions()
        await self.client.list_undone_transactions()

        self.assertEqual(
            self.api.routes,
            [
                "GET /transactions/pending",
                "GET /transactions/undone",
            ],
        )

    async def test_04_path_values_are_encoded_and_unusable_ones_refused(self):
        self.script(json_answer(CURRENCY))
        await self.client.get_currency("a b/c")
        self.assertEqual(self.api.routes, ["GET /currencies/a%20b%2Fc"])

        for abbreviation in ("", ".", ".."):
            with self.subTest(abbreviation), self.assertRaises(ValueError):
                await self.client.get_currency(abbreviation)

            with self.subTest(to_currency=abbreviation), self.assertRaises(ValueError):
                await self.create("OAT", abbreviation)

        self.assertEqual(len(self.api.requests), 1)

    async def test_05_a_slash_at_the_end_of_the_base_url_changes_nothing(self):
        self.script(json_answer([]), json_answer([]))

        await self.client.list_currencies()
        await self.new_client(base_url=f"{self.api.base_url}/").list_currencies()

        self.assertEqual(self.api.routes, ["GET /currencies"] * 2)

    async def test_26_create_looks_up_both_ids_on_every_call(self):
        self.script(json_answer(TRANSACTION, 201), json_answer(TRANSACTION, 201))

        for _ in range(2):
            self.api.requests.clear()
            await self.create("oat", "TKT")

            self.assertEqual(
                self.api.routes,
                ["GET /currencies/oat", "GET /currencies/TKT", "POST /transactions"],
            )
            posted = json.loads(self.api.requests[-1].body)
            self.assertEqual(posted["fromCurrencyId"], OAT_ID)
            self.assertEqual(posted["toCurrencyId"], TKT_ID)

    async def test_26_create_posts_nothing_when_a_lookup_fails(self):
        message = "No currency called ZZZ."
        self.script(json_answer({"message": message, "field": None}, 404))

        with self.assertRaises(ApiError) as caught:
            await self.create("oat", "ZZZ")

        self.assertEqual(caught.exception.message, message)
        self.assertEqual(
            self.api.routes, ["GET /currencies/oat", "GET /currencies/ZZZ"]
        )

    async def create(self, from_currency, to_currency):
        return await self.client.create_transaction(
            user_id=USER_ID,
            from_currency=from_currency,
            to_currency=to_currency,
            amount=Decimal(5),
        )


if __name__ == "__main__":
    main()
