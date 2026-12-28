import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import main

from fake_api import (
    CURRENCY,
    EVENT,
    NO_CONTENT,
    OAT_ID,
    TKT_ID,
    TRANSACTION,
    TRANSACTION_ID,
    USER_ID,
    Answer,
    ApiTestCase,
    json_answer,
    without,
)

from discoin import (
    EventName,
    EventTransaction,
    InvalidDataError,
    TransactionEvent,
    TransactionStatus,
    Trigger,
    TriggerKind,
    UndoneAction,
)
from discoin._decoding import decode_event, parse_json


def decoded_event(**fields):
    return decode_event(parse_json(json.dumps({**EVENT, **fields})))


class DataTests(ApiTestCase):
    async def list_pending(self, *transactions):
        self.script(json_answer(list(transactions)))

        return await self.client.list_pending_transactions()

    async def test_06_timestamps_decode_to_the_right_moment(self):
        for text, moment in {
            "2026-11-20T14:02:11Z": datetime(
                2026, 11, 20, 14, 2, 11, tzinfo=timezone.utc
            ),
            "2026-11-20T15:30:00.250000Z": datetime(
                2026, 11, 20, 15, 30, 0, 250000, tzinfo=timezone.utc
            ),
            "2026-11-20T15:30:00.123456789Z": datetime(
                2026, 11, 20, 15, 30, 0, 123456, tzinfo=timezone.utc
            ),
        }.items():
            with self.subTest(text):
                [found] = await self.list_pending(
                    {**TRANSACTION, "submittedAt": text, "handledAt": text}
                )
                self.assertEqual(found.submitted_at, moment)
                self.assertEqual(found.handled_at, moment)
                self.assertEqual(found.submitted_at.utcoffset(), timedelta(0))

    async def test_06_other_timestamps_are_invalid(self):
        for text in (
            "2026-11-20T14:02:11",
            "2026-11-20T14:02:11+00:00",
            "2026-11-20T14:02:11.1234567890Z",
            "2026-02-30T14:02:11Z",
            "2026-11-20",
        ):
            with self.subTest(text), self.assertRaises(InvalidDataError):
                await self.list_pending({**TRANSACTION, "submittedAt": text})

    async def test_07_unknown_values_are_kept_and_extra_fields_ignored(self):
        [found] = await self.list_pending(
            {**TRANSACTION, "status": "Frozen", "extra": {"a": 1}}
        )
        self.assertEqual(found.status, "Frozen")

        event = decoded_event(event="transaction.new", extra=1)
        self.assertEqual(event.event, "transaction.new")
        self.assertIsNone(event.triggered_by)

    async def test_07_every_field_of_an_event_is_decoded(self):
        trigger = {"kind": "owner", "botId": "019a8b20-1a01-7c10-9e01-6a1b2c3d4e01"}
        undone = {
            **EVENT["transaction"],
            "status": "Cancelled",
            "handledAt": "2026-11-20T15:30:00.250000Z",
        }
        self.assertEqual(
            decoded_event(transaction=undone, triggeredBy=trigger),
            TransactionEvent(
                id=41,
                attempt=1,
                event=EventName.CREATED,
                test=False,
                transaction=EventTransaction(
                    id=TRANSACTION_ID,
                    user_id=USER_ID,
                    from_currency_id=OAT_ID,
                    to_currency_id=TKT_ID,
                    amount=Decimal(250),
                    payout=Decimal("23.5"),
                    status=TransactionStatus.CANCELLED,
                    submitted_at=datetime(
                        2026, 11, 20, 14, 2, 11, 507000, tzinfo=timezone.utc
                    ),
                    handled_at=datetime(
                        2026, 11, 20, 15, 30, 0, 250000, tzinfo=timezone.utc
                    ),
                ),
                triggered_by=Trigger(kind=TriggerKind.OWNER, bot_id=trigger["botId"]),
            ),
        )

    async def test_07_a_trigger_can_be_null_and_have_no_bot(self):
        for trigger, expected in [
            (None, None),
            ({"kind": "admins"}, Trigger(kind=TriggerKind.ADMINS, bot_id=None)),
        ]:
            with self.subTest(trigger):
                event = decoded_event(triggeredBy=trigger)
                self.assertEqual(event.triggered_by, expected)

    async def test_07_the_constants_have_the_values_of_the_api(self):
        for group, values in {
            TransactionStatus: {
                "PENDING": "Pending",
                "COMPLETED": "Completed",
                "REFUNDED": "Refunded",
                "CANCELLED": "Cancelled",
                "REVERSED": "Reversed",
            },
            EventName: {
                "CREATED": "transaction.created",
                "CANCELLED": "transaction.cancelled",
                "REVERSED": "transaction.reversed",
                "SENT_COMPLETED": "transaction.sent.completed",
                "SENT_REFUNDED": "transaction.sent.refunded",
                "SENT_CANCELLED": "transaction.sent.cancelled",
                "SENT_REVERSED": "transaction.sent.reversed",
            },
            TriggerKind: {"ADMINS": "admins", "OWNER": "owner"},
            UndoneAction: {
                "GIVE_BACK": "GiveBack",
                "TAKE_BACK": "TakeBack",
            },
        }.items():
            found = {
                name: value for name, value in vars(group).items() if name[0] != "_"
            }
            self.assertEqual(found, values)

    async def test_08_missing_or_wrong_fields_raise_invalid_data_error(self):
        for name, broken in {
            "no payout": without(TRANSACTION, "payout"),
            "number as user ID": {**TRANSACTION, "userId": 412358906715234305},
            "no handledAt": without(TRANSACTION, "handledAt"),
            "true as amount": {**TRANSACTION, "amount": True},
        }.items():
            with self.subTest(name), self.assertRaises(InvalidDataError):
                await self.list_pending(broken)

        self.assertEqual(self.wait.seconds, [])

    async def test_08_answers_that_are_not_json_raise_invalid_data_error(self):
        for body in (b"", b"<html>", b"[NaN]", b"\xff", b"{}"):
            with self.subTest(body), self.assertRaises(InvalidDataError):
                self.script(Answer(200, body))
                await self.client.list_currencies()

    async def test_09_a_204_with_a_content_type_and_no_body_is_a_success(self):
        self.script(NO_CONTENT)

        self.assertIsNone(
            await self.client.mark_transaction_handled(TRANSACTION_ID, "GiveBack")
        )

    async def test_25_money_is_exact(self):
        body = b'{"payout": 12345678901234567.123456789}'
        self.script(Answer(200, body), Answer(200, b'{"payout": 5}'))

        exact = await self.client.get_quote("OAT", "TKT", Decimal("0.1"))
        whole = await self.client.get_quote("OAT", "TKT", Decimal(5))

        self.assertEqual(exact, Decimal("12345678901234567.123456789"))
        self.assertIsInstance(whole, Decimal)

    async def test_25_money_is_read_without_a_float(self):
        self.script(json_answer({**CURRENCY, "reserve": 99999999999999.98}))

        currency = await self.client.get_currency("ABC")

        self.assertEqual(str(currency.reserve), "99999999999999.98")

    async def test_25_money_is_sent_without_a_float(self):
        amount = Decimal("0.1") + Decimal("0.2")
        self.script(json_answer(TRANSACTION, 201), json_answer({"payout": 1}))

        await self.create(amount)
        await self.client.get_quote("OAT", "TKT", amount)

        created, quoted = self.api.requests_after_lookups
        self.assertEqual(json.loads(created.body)["amount"], "0.3")
        self.assertTrue(quoted.target.endswith("&amount=0.3"), quoted.target)

    async def test_25_money_that_is_not_a_decimal_is_refused(self):
        for amount in (0.1 + 0.2, 5, "5"):
            with self.subTest(amount):
                with self.assertRaises(TypeError):
                    await self.create(amount)

                with self.assertRaises(TypeError):
                    await self.client.get_quote("OAT", "TKT", amount)

        self.assertEqual(self.api.requests, [])

    async def test_25_money_too_long_to_write_out_is_refused(self):
        for text in (
            "1e-101",
            "1e101",
            "1e-999999999",
            "1e999999999",
            "-1e999999999",
            "0e-999999999",
        ):
            with self.subTest(text):
                with self.assertRaises(ValueError):
                    await self.create(Decimal(text))

                with self.assertRaises(ValueError):
                    await self.client.get_quote("OAT", "TKT", Decimal(text))

        self.assertEqual(self.api.requests, [])

    async def create(self, amount):
        return await self.client.create_transaction(
            user_id="1", from_currency="OAT", to_currency="TKT", amount=amount
        )

    async def test_currency_values_are_floats(self):
        self.script(json_answer({**CURRENCY, "change24h": 0, "valueHistory": [1, 2.5]}))

        currency = await self.client.get_currency("ABC")

        self.assertIsInstance(currency.change_24h, float)
        self.assertEqual(currency.value_history, (1.0, 2.5))
        self.assertIsInstance(currency.value_history[0], float)


if __name__ == "__main__":
    main()
