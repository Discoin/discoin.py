import asyncio
import json
from decimal import Decimal
from unittest import main, mock

from fake_api import (
    CURRENCY,
    NO_CONTENT,
    SERVER_ERROR,
    TEST_TOKEN,
    TOKEN,
    Answer,
    ApiTestCase,
    BadMessage,
    Break,
    Close,
    LastWords,
    Message,
    NoAnswer,
    OnlyPings,
    PingThenBreak,
    event,
    json_answer,
    transaction,
    undone,
    unused_url,
    without,
)

from discoin import (
    ApiError,
    DiscoinClient,
    EventName,
    TransactionStatus,
    UndoneAction,
    _live_feed,
)
from discoin._live_feed import LiveFeed

PENDING = "GET /transactions/pending"
UNDONE = "GET /transactions/undone?limit=100"
PASS = [PENDING, UNDONE]
LIVE_FEED_IS_OFF = (
    "The live feed is off: Discoin sends the events of this bot to the URL set on the Bot owner page, "
    "so this client handles no transactions. "
    "Remove that URL to use the live feed, "
    "or turn off the live_feed option to hide this warning."
)


def named_event(event_id, name, **fields):
    return {**event(event_id), "event": name, **fields}


def transactions(*ids):
    return json_answer([transaction(name) for name in ids])


def undone_transactions(*ids):
    return json_answer([undone(name) for name in ids])


def mark(transaction_id, action=UndoneAction.GIVE_BACK):
    return f"PUT /transactions/{transaction_id}/handled?action={action}"


def result(event_id):
    return f"POST /events/{event_id}/result"


class NothingToDo(list):
    """Has an answer for every request of a bot to which nothing happens."""

    def pop(self, _):
        return NothingToDoAnswer()


class NothingToDoAnswer:
    async def send(self, request):
        return await self.answer_for(request).send(request)

    def answer_for(self, request):
        if request.method == "GET":
            return json_answer([])

        if request.method == "PATCH":
            return json_answer(transaction("settled"))

        return NO_CONTENT


class Bot(DiscoinClient):
    """Remembers each call, and answers or raises what the test gave for that ID."""

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.calls = []
        self.answers = {}

    def answer(self, method, item):
        self.calls.append((method, item.id))
        answer = self.answers.get(item.id, TransactionStatus.COMPLETED)

        if isinstance(answer, BaseException):
            raise answer

        return answer

    async def on_transaction_received(self, transaction):
        return self.answer("received", transaction)

    async def on_transaction_undone(self, transaction):
        self.answer("undone", transaction)

    async def on_transaction_paid(self, transaction):
        self.answer("paid", transaction)


class RunTestCase(ApiTestCase):
    client_class = Bot

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.api.answers = NothingToDo()
        next_events = LiveFeed.next_events

        async def watched_next_events(feed):
            self.api.bot_waits.set()

            return await next_events(feed)

        patch = mock.patch.object(LiveFeed, "next_events", watched_next_events)
        patch.start()
        self.addCleanup(patch.stop)

    def on(self, route, *answers):
        self.api.answers_by_route[route] = list(answers)

    def feed(self, *steps):
        self.api.connections.append(list(steps))

    def start_over(self):
        self.api.requests.clear()
        self.api.opened.clear()
        self.api.idle.clear()
        self.api.bot_waits.clear()
        self.wait.seconds.clear()
        self.wait.reached_last.clear()

    async def run_until_idle(self, client=None):
        """Run the bot until it got everything of the live feed and waits for more, then stop it."""
        task = asyncio.create_task((client or self.client).run())
        idle = asyncio.create_task(self.api.idle.wait())
        await asyncio.wait([task, idle], return_when="FIRST_COMPLETED", timeout=10)
        idle.cancel()

        if task.done():
            task.result()

        self.assertTrue(self.api.idle.is_set(), "the bot never waited for more")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    def bodies(self, method, ending=""):
        return {
            request.target.split("/")[3]: json.loads(request.body)
            for request in self.api.requests
            if request.method == method and request.target.endswith(ending)
        }

    @property
    def settled(self):
        return {name: body["status"] for name, body in self.bodies("PATCH").items()}

    @property
    def reported(self):
        return {
            name: body["handled"]
            for name, body in self.bodies("POST", "/result").items()
        }


class RunTests(RunTestCase):
    async def test_08_an_event_that_cannot_be_read_is_reported_not_handled(self):
        unreadable = [without(event(1), "attempt"), {"event": "no ID"}, "text"]
        self.feed(Message((*unreadable, event(2))))

        with self.assertLogs("discoin", "ERROR") as logs:
            await self.run_until_idle()

        self.assertEqual(len(logs.records), 3)
        self.assertEqual(self.reported, {"1": False, "2": True})

    async def test_17_a_pending_transaction_is_settled_as_the_bot_answers(self):
        self.client.answers = {
            "b": TransactionStatus.REFUNDED,
            "c": RuntimeError("no database"),
            "d": None,
            "e": asyncio.CancelledError(),
            "f": asyncio.TimeoutError(),
        }
        self.on(PENDING, transactions(*"abcdefg"))

        with self.assertLogs("discoin", "ERROR") as logs:
            await self.run_until_idle()

        self.assertEqual(self.client.calls, [("received", name) for name in "abcdefg"])
        self.assertEqual(
            self.settled, {"a": "Completed", "b": "Refunded", "g": "Completed"}
        )
        self.assertEqual(len(logs.records), 4)
        self.assertIn("Transaction c", logs.output[0])
        self.assertIn("no database", logs.output[0])

    async def test_17_an_unreadable_pending_transaction_is_skipped(self):
        unreadable = without(transaction("a"), "payout")
        self.on(PENDING, json_answer([unreadable, "text", transaction("b")]))

        with self.assertLogs("discoin", "ERROR") as logs:
            await self.run_until_idle()

        self.assertEqual(len(logs.records), 2)
        self.assertEqual(self.settled, {"b": "Completed"})

    async def test_17_a_transaction_that_is_no_longer_pending_is_done(self):
        self.on(PENDING, transactions("a", "b"))
        self.on("PATCH /transactions/a", Answer(400))
        self.feed(Message(), Message(after=60))

        with self.assertNoLogs("discoin"):
            await self.run_until_idle()

        self.assertEqual(list(self.settled), ["a", "b"])
        self.assertEqual(self.api.routes.count(PENDING), 1)

    async def test_18_a_refused_bot_touches_nothing(self):
        for code in (4409, 4401):
            with self.subTest(code):
                self.start_over()
                self.on(PENDING, transactions("a"))
                self.on(UNDONE, undone_transactions("b"))
                self.feed(Close(code, "That API token isn't valid."))

                if code == 4409:
                    with self.assertLogs("discoin", "DEBUG") as logs:
                        self.assertIsNone(await self.client.run())

                    self.assertEqual(
                        [record.getMessage() for record in logs.records],
                        [LIVE_FEED_IS_OFF],
                    )
                else:
                    with self.assertRaises(ApiError) as caught:
                        await self.client.run()

                    self.assertEqual(caught.exception.status, 401)
                    self.assertEqual(
                        caught.exception.message, "That API token isn't valid."
                    )
                    self.assertIsNone(caught.exception.field)

                self.assertEqual(len(self.api.opened), 1)
                self.assertEqual(self.api.requests, [])
                self.assertEqual(self.client.calls, [])
                self.assertEqual(self.wait.seconds, [])

    async def test_18_a_live_feed_that_is_closed_later_ends_run(self):
        self.feed(Message(), Close(4409))

        with self.assertLogs("discoin", "WARNING") as logs:
            await self.client.run()

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(self.api.routes, PASS)

    async def test_18_a_refused_list_ends_run(self):
        for route in PASS:
            with self.subTest(route), self.assertRaises(ApiError) as caught:
                self.start_over()
                self.on(route, Answer(401))
                await self.client.run()

            self.assertEqual(caught.exception.status, 401)

    async def test_19_an_event_about_the_lists_starts_a_new_pass(self):
        for name in (
            EventName.CREATED,
            EventName.CANCELLED,
            EventName.REVERSED,
            EventName.SENT_REFUNDED,
            EventName.SENT_CANCELLED,
            EventName.SENT_REVERSED,
        ):
            with self.subTest(name):
                self.start_over()
                self.feed(Message(), Message((named_event(1, name),)), Message())

                await self.run_until_idle()

                self.assertEqual(self.api.routes, [*PASS, result(1), *PASS])
                self.assertEqual(self.reported, {"1": True})
                self.assertEqual(self.client.calls, [])

    async def test_19_what_was_left_undone_comes_again_after_60_seconds(self):
        unreadable = Answer(200, b"<html>")
        failures = {
            "a method raised": (PENDING, transactions("raises")),
            "a method raised on an undone one": (UNDONE, undone_transactions("raises")),
            "a transaction can't be read": (PENDING, json_answer(["text"])),
            "the pending list can't be read": (PENDING, unreadable),
            "the undone list can't be read": (UNDONE, unreadable),
        }
        self.client.answers = {"raises": RuntimeError("no database")}

        for name, (route, answer) in failures.items():
            with self.subTest(name), self.assertLogs("discoin", "ERROR") as logs:
                self.start_over()
                self.on(route, answer)
                self.feed(Message(), Message(after=59), Message(after=1), Message())

                await self.run_until_idle()

                self.assertEqual(self.api.routes, PASS * 2)
                self.assertEqual(len(logs.records), 1)

    async def test_19_a_transaction_that_cannot_be_marked_comes_again(self):
        for route, told in [
            (PENDING, "PATCH /transactions/a"),
            (UNDONE, mark("a")),
        ]:
            with self.subTest(route), self.assertLogs("discoin", "WARNING") as logs:
                self.start_over()
                self.on(route, undone_transactions("a"), undone_transactions("a"))
                self.on(told, Answer(403))
                self.feed(Message(), Message(after=60), Message(after=60))

                await self.run_until_idle()

                self.assertEqual(self.api.routes.count(told), 2)
                self.assertEqual(self.api.routes.count(PENDING), 2)
                self.assertEqual(len(logs.records), 1)

    async def test_19_a_test_token_reads_the_lists_every_60_seconds(self):
        quiet = [Message(), Message(after=30), Message(after=30), Message(after=60)]

        for token, passes in [(TEST_TOKEN, 3), (TOKEN, 1)]:
            with self.subTest(token):
                self.start_over()
                self.feed(*quiet)

                await self.run_until_idle(self.new_client(token=token))

                self.assertEqual(self.api.routes, PASS * passes)

    async def test_19_a_failed_report_does_not_end_run(self):
        self.feed(Message((event(1), event(2))))
        self.on(result(1), Answer(409))

        with self.assertLogs("discoin", "WARNING") as logs:
            await self.run_until_idle()

        self.assertIn("Event 1", logs.output[0])
        self.assertEqual(list(self.reported), ["1", "2"])

    async def test_20_a_transaction_that_is_listed_twice_is_undone_and_marked_twice(
        self,
    ):
        actions = [UndoneAction.GIVE_BACK, UndoneAction.TAKE_BACK]
        self.on(UNDONE, json_answer([undone("a", action) for action in actions]))
        found = []

        async def remember(transaction):
            found.append((transaction.id, transaction.action))

        with mock.patch.object(Bot, "on_transaction_undone", staticmethod(remember)):
            await self.run_until_idle()

        self.assertEqual(found, [("a", action) for action in actions])
        self.assertEqual(
            self.api.routes, [*PASS, *[mark("a", action) for action in actions]]
        )

    async def test_20_marks_only_what_the_bot_dealt_with(self):
        self.client.answers = {"b": RuntimeError("no database")}
        unreadable = without(undone("c"), "action")
        self.on(
            UNDONE,
            json_answer([undone("a"), undone("b"), unreadable, undone("d")]),
        )

        with self.assertLogs("discoin", "ERROR") as logs:
            await self.run_until_idle()

        self.assertEqual(len(logs.records), 2)
        self.assertIn("Transaction b", logs.output[0])
        self.assertEqual(self.client.calls, [("undone", name) for name in "abd"])
        self.assertEqual(self.api.routes, [*PASS, mark("a"), mark("d")])

    async def test_20_reads_the_undone_list_again_after_a_full_batch(self):
        full = undone_transactions(*[f"t{number}" for number in range(100)])

        for name, last_mark, lists_read in [
            ("all marked", NO_CONTENT, 2),
            ("one mark failed", Answer(404), 1),
        ]:
            with self.subTest(name):
                self.start_over()
                self.on(UNDONE, full)
                self.on(mark("t99"), last_mark)

                await self.run_until_idle()

                self.assertEqual(self.api.routes.count(UNDONE), lists_read)

    async def test_21_a_test_event_is_completed_and_pays_nobody(self):
        test_id = event(1)["transaction"]["id"]
        answered = "Answered the test from the Bot owner page."

        for name, answer, handled, logged in [
            ("passed", json_answer(transaction(test_id)), True, answered),
            ("refused", Answer(403), False, "was not handled"),
        ]:
            with self.subTest(name):
                self.start_over()
                test = named_event(1, EventName.CREATED, test=True)
                self.feed(Message(), Message((test,)))
                self.on(f"PATCH /transactions/{test_id}", answer)

                with self.assertLogs("discoin", "INFO") as logs:
                    await self.run_until_idle()

                self.assertIn(logged, logs.output[0])
                self.assertEqual(self.settled, {test_id: "Completed"})
                self.assertEqual(self.reported, {"1": handled})
                self.assertEqual(self.client.calls, [])
                self.assertEqual(self.api.routes.count(PENDING), 1)

    async def test_21_a_test_that_is_marked_or_expired_is_finished(self):
        test_id = event(1)["transaction"]["id"]

        for status in (400, 404):
            with self.subTest(status):
                self.start_over()
                test = named_event(1, EventName.CREATED, test=True)
                self.feed(Message((test,)))
                self.on(f"PATCH /transactions/{test_id}", Answer(status))

                with self.assertNoLogs("discoin"):
                    await self.run_until_idle()

                self.assertEqual(self.reported, {"1": True})
                self.assertEqual(self.client.calls, [])

    async def test_21_a_paid_transaction_is_handed_over(self):
        paid = [named_event(number, EventName.SENT_COMPLETED) for number in (1, 2)]
        paid[1]["transaction"]["id"] = "raises"
        self.client.answers = {"raises": RuntimeError("closed DMs")}
        self.feed(Message(), Message(tuple(paid)))

        with self.assertLogs("discoin", "ERROR") as logs:
            await self.run_until_idle()

        self.assertEqual(
            self.client.calls,
            [("paid", paid[0]["transaction"]["id"]), ("paid", "raises")],
        )
        self.assertEqual(self.reported, {"1": True, "2": False})
        self.assertEqual(self.api.routes.count(PENDING), 1)
        self.assertIn("Event 2 of transaction raises", logs.output[0])

    async def test_27_run_needs_the_two_methods(self):
        class OnlyReceives(DiscoinClient):
            async def on_transaction_received(self, transaction):
                return TransactionStatus.COMPLETED

        for client_class in (DiscoinClient, OnlyReceives):
            with self.subTest(client_class.__name__):
                self.client_class = client_class
                self.start_over()
                client = self.new_client()

                with self.assertRaises(NotImplementedError) as caught:
                    await client.run()

                self.assertIn("on_transaction_undone", str(caught.exception))
                self.assertEqual(self.api.opened, [])

                self.on("GET /currencies", json_answer([CURRENCY]))
                self.assertEqual(len(await client.list_currencies()), 1)

    async def test_28_without_the_live_feed_run_does_nothing(self):
        for client_class in (Bot, DiscoinClient):
            with self.subTest(client_class.__name__):
                self.client_class = client_class
                self.start_over()
                client = self.new_client(live_feed=False)

                with self.assertNoLogs("discoin"):
                    self.assertIsNone(await client.run())

                self.assertEqual(self.api.opened, [])
                self.assertEqual(self.api.requests, [])

                self.on("POST /transactions", json_answer(transaction("a"), 201))
                created = await client.create_transaction(
                    user_id="1",
                    from_currency="OAT",
                    to_currency="TKT",
                    amount=Decimal(5),
                )
                self.assertEqual(created.id, "a")


class ConnectionTests(RunTestCase):
    async def test_29_one_connection_with_the_token_and_no_requests(self):
        self.feed(*[Message(after=15) for _ in range(20)])

        with self.assertNoLogs("discoin"):
            await self.run_until_idle()

        [opened] = self.api.opened
        self.assertEqual(opened.route, "GET /api/events/live")
        self.assertEqual(opened.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(opened.headers["User-Agent"], "discoin-python/5.0.0")
        self.assertEqual(self.api.routes, PASS)
        self.assertEqual(self.wait.seconds, [])

    async def test_29_the_limit_of_a_request_does_not_end_the_connection(self):
        client = self.new_client(timeout_seconds=0.2)
        task = asyncio.create_task(client.run())
        await asyncio.wait_for(self.api.idle.wait(), 10)

        await asyncio.sleep(0.5)

        self.assertEqual(len(self.api.opened), 1)
        self.assertFalse(task.done())
        self.assertIsNone(self.api.close_code)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_30_connects_again_after_a_connection_that_broke(self):
        for name, ending in {
            "broke": Break(),
            "closed": Close(1012),
            "not JSON": BadMessage("<html>"),
            "no list of events": BadMessage('{"events": {}}'),
        }.items():
            with self.subTest(name), self.assertLogs("discoin", "WARNING") as logs:
                self.start_over()
                self.feed(Message(), ending)
                self.feed(Message())

                await self.run_until_idle()

                self.assertEqual(self.wait.seconds, [1])
                self.assertEqual(len(self.api.opened), 2)
                self.assertEqual(self.api.routes, PASS * 2)
                [warning] = [record.getMessage() for record in logs.records]
                self.assertTrue(warning.startswith("The live feed was interrupted: "))
                self.assertTrue(warning.endswith(". Connecting again in 1 seconds"))

    async def test_30_the_waits_grow_until_a_message_comes(self):
        refused = Answer(503)
        self.api.connections = [
            *[refused] * 7,
            [Close(1011)],
            [Message(), Break()],
            [Message()],
        ]

        with self.assertLogs("discoin", "WARNING") as logs:
            await self.run_until_idle()

        self.assertEqual(self.wait.seconds, [1, 2, 4, 8, 16, 30, 30, 30, 1])
        self.assertIn("interrupted: HTTP 503.", logs.output[0])
        self.assertEqual(self.api.routes, PASS * 2)

    async def test_30_connects_again_when_nothing_listens_or_answers(self):
        slow = self.new_client(timeout_seconds=0.2)
        self.api.connections = [NoAnswer()]

        for client in (self.new_client(base_url=unused_url()), slow):
            self.start_over()
            await self.run_until_wait(1, client.run())
            self.assertEqual(self.wait.seconds, [1])
            self.assertEqual(self.api.requests, [])

    async def test_30_connects_again_after_60_seconds_of_silence(self):
        self.assertEqual(_live_feed.LONGEST_SILENCE_SECONDS, 60)
        self.wait.last = 1

        with mock.patch.object(_live_feed, "LONGEST_SILENCE_SECONDS", 0.2):
            await self.run_until_wait(1, self.client.run())

        self.assertEqual(self.wait.seconds, [1])

    async def test_30_a_ping_does_not_count_as_a_message(self):
        self.feed(OnlyPings())

        with (
            mock.patch.object(_live_feed, "LONGEST_SILENCE_SECONDS", 0.2),
            self.assertLogs("discoin", "WARNING") as logs,
        ):
            await self.run_until_wait(1, self.client.run())

        self.assertIn("No message for 0.2 seconds", logs.output[0])

    async def test_30_connects_again_when_a_ping_came_before_the_break(self):
        self.client_class = BusyBot
        self.feed(PingThenBreak((named_event(1, EventName.SENT_COMPLETED),)))
        self.feed(Message())

        with self.assertLogs("discoin", "WARNING") as logs:
            await self.run_until_idle(self.new_client())

        self.assertEqual(self.wait.seconds, [1])
        self.assertIn("The connection broke", logs.output[0])

    async def test_30_messages_that_came_before_the_close_are_handled_first(self):
        self.client_class = BusyBot
        client = self.new_client()
        paid = [named_event(number, EventName.SENT_COMPLETED) for number in (1, 2, 3)]
        self.feed(LastWords(tuple(Message((one,)) for one in paid), 4409))

        with self.assertLogs("discoin", "WARNING") as logs:
            await asyncio.wait_for(client.run(), 10)

        self.assertEqual(
            [record.getMessage() for record in logs.records], [LIVE_FEED_IS_OFF]
        )
        self.assertEqual(self.reported, {"1": True, "2": True, "3": True})
        self.assertEqual(len(self.api.opened), 1)

    async def test_30_only_a_message_that_can_be_read_sets_the_waits_back(self):
        too_many = [Close(4429, "Too many requests.")]
        self.api.connections = [
            Answer(503),
            too_many,
            [BadMessage("<html>")],
            [Message(), Break()],
            [Message()],
        ]

        with self.assertLogs("discoin", "WARNING"):
            await self.run_until_idle()

        self.assertEqual(self.wait.seconds, [1, 60, 2, 1])

    async def test_30_waits_60_seconds_after_too_many_requests(self):
        self.feed(Close(4429, "Too many requests."))
        self.feed(Message())

        with self.assertLogs("discoin", "WARNING") as logs:
            await self.run_until_idle()

        self.assertEqual(self.wait.seconds, [60])
        self.assertIn("Too many requests.", logs.output[0])


class BusyBot(Bot):
    """Is still at work when the connection breaks."""

    async def on_transaction_paid(self, transaction):
        await super().on_transaction_paid(transaction)
        await asyncio.sleep(0.2)


class SlowBot(Bot):
    """Works on a transaction until the test lets it finish."""

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.started = asyncio.Event()
        self.may_finish = asyncio.Event()

    def answer(self, method, item):
        self.started.set()

        return super().answer(method, item)

    async def on_transaction_received(self, transaction):
        status = await super().on_transaction_received(transaction)
        await self.may_finish.wait()

        return status

    async def on_transaction_undone(self, transaction):
        await super().on_transaction_undone(transaction)
        await self.may_finish.wait()

    async def on_transaction_paid(self, transaction):
        await super().on_transaction_paid(transaction)
        await self.may_finish.wait()


class StopTests(RunTestCase):
    client_class = SlowBot

    async def test_22_a_stop_ends_the_wait_for_a_message_and_closes(self):
        await self.run_until_idle()
        await asyncio.sleep(0.05)

        self.assertEqual(self.api.close_code, 1000)

    async def test_22_a_stop_ends_the_wait_to_connect_again(self):
        self.api.connections = [Answer(503)]

        await self.run_until_wait(1, self.client.run())

        self.assertEqual(len(self.api.opened), 1)

    async def test_22_a_stop_lets_the_work_finish(self):
        paid = tuple(named_event(number, EventName.SENT_COMPLETED) for number in (1, 2))
        patch = "PATCH /transactions/a"

        for name, answers, message, told, routes in [
            (
                "received",
                {PENDING: transactions("a", "b")},
                Message(),
                patch,
                [PENDING],
            ),
            (
                "undone",
                {UNDONE: undone_transactions("a", "b")},
                Message(),
                mark("a"),
                PASS,
            ),
            ("paid", {}, Message(paid), result(1), []),
        ]:
            with self.subTest(name):
                self.start_over()
                client = self.new_client()
                self.feed(message)
                for route, answer in answers.items():
                    self.on(route, answer)
                self.on(told, SERVER_ERROR)

                await self.stop_during_work(client)

                self.assertEqual(len(client.calls), 1)
                self.assertEqual(self.api.routes, [*routes, told, told])

    async def stop_during_work(self, client):
        task = asyncio.create_task(client.run())
        await asyncio.wait_for(client.started.wait(), 10)

        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0.01)

        self.assertFalse(task.done())
        client.may_finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await task


if __name__ == "__main__":
    main()
