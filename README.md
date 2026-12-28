# Discoin for Python

This is the official Discoin library for Python. [Discoin](https://discoin.dev) is an exchange for the currencies of Discord bots: a user of one bot converts coins into the currency of another bot. Discoin itself never holds a user's coins. Each bot adds and removes coins in its own database, and Discoin records what each bot has to do.

* [Library documentation](https://discoinpy.readthedocs.io)
* [API documentation](https://discoin.dev/api/docs)

## Requirements
* Python 3.10 or later
* aiohttp

## Installation
```bash
$ pip install discoin
```

For faster requests, install with speedups:
```bash
$ pip install discoin[speedups]
```

## First request
```python
import asyncio

from discoin import DiscoinClient


async def main():
    async with DiscoinClient("<TOKEN>") as client:
        for currency in await client.list_currencies():
            print(currency.abbreviation, currency.name)


asyncio.run(main())
```

The token comes from the Bot owner page on Discoin. Methods take the abbreviation of a currency, like `OAT`, in any case. Amounts are `Decimal`, and Discord user IDs are strings.

## Live feed
[`examples/live_feed.py`](https://github.com/Discoin/discoin.py/blob/master/examples/live_feed.py) runs on its own, without Discord, and prints every transaction of your bot as it happens. Download it and start it with the token of your bot:

```bash
$ DISCOIN_TOKEN="<TOKEN>" python live_feed.py
```

In PowerShell:
```powershell
$env:DISCOIN_TOKEN = "<TOKEN>"; python live_feed.py
```

If the live feed is closed for the bot, the library warns about it, and the program ends.

**Warning:** it completes real transactions and pays nobody. Use it with a bot that has no real users. Press Test on the Bot owner page to see it answer.

## Using it in a bot
Make your own class from `DiscoinClient`, override what happens to a transaction, and call `run`. The library does the rest: it starts the live feed of your bot's events, catches up after the bot was offline, tries again, and tells Discoin what your bot did.

Three rules keep coins right:

1. Save the transaction ID in the same database transaction that moves the coins, and check it first. Discoin can hand a bot the same transaction twice. So never pay an ID that was paid or undone before, and never do the same action twice for one ID.
2. Move coins only in `on_transaction_received` and `on_transaction_undone`, and when a user starts a conversion. Never in `on_transaction_paid`.
3. Let only one thing handle the transactions of a bot. That is one `run`, or something else and no `run`.

In this example, `store` is your bot's own database, and `tell_user` sends a message on Discord. The library contains neither.

```python
import asyncio
import logging

from discoin import (
    ApiError,
    DiscoinClient,
    DiscoinError,
    OutcomeUnknownError,
    TransactionStatus,
    UndoneAction,
)

logger = logging.getLogger(__name__)


class Exchange(DiscoinClient):
    def __init__(self, token, store, tell_user):
        super().__init__(token)
        self.store = store
        self.tell_user = tell_user

    async def on_transaction_received(self, transaction):
        # Does nothing if the ID was paid before, or undone before with any action
        await self.store.pay_once(
            transaction.id,
            transaction.user_id,
            transaction.to_currency.abbreviation,
            transaction.payout,
        )

        return TransactionStatus.COMPLETED

    async def on_transaction_undone(self, transaction):
        # One database transaction, so all of it is saved or nothing
        async with self.store.transaction() as store:
            # By ID and action: a bot that runs both currencies gets the same ID once for each action
            if await store.was_undone(transaction.id, transaction.action):
                return

            if transaction.action == UndoneAction.GIVE_BACK:
                await store.give(
                    transaction.user_id,
                    transaction.from_currency.abbreviation,
                    transaction.amount,
                )

            if transaction.action == UndoneAction.TAKE_BACK:
                if await store.was_paid(transaction.id):
                    await store.take(
                        transaction.user_id,
                        transaction.to_currency.abbreviation,
                        transaction.payout,
                    )

            await store.save_undone(transaction.id, transaction.action)

    async def on_transaction_paid(self, transaction):
        # The other bot paid the user. This moves no coins
        await self.tell_user(
            transaction.user_id, f"Your conversion {transaction.id} was paid."
        )

    async def convert(self, user_id, amount, from_currency, to_currency):
        """Converts coins of a user, and returns what to tell them. The currencies are abbreviations"""
        # Taking a negative amount would give coins away
        if amount <= 0:
            return "The amount must be above 0."

        await self.store.take(user_id, from_currency, amount)

        try:
            transaction = await self.create_transaction(
                user_id=user_id,
                from_currency=from_currency,
                to_currency=to_currency,
                amount=amount,
            )
        except asyncio.CancelledError:
            # It may exist, so keep the coins and don't send it again
            logger.error("Check the conversion of %s by user %s", amount, user_id)
            raise
        except OutcomeUnknownError as error:
            # The same
            logger.error(
                "Check the conversion of %s by user %s: %s", amount, user_id, error
            )

            return "Your conversion is being checked."
        except (DiscoinError, TypeError, ValueError) as error:
            # Nothing was created
            await self.store.give(user_id, from_currency, amount)
            logger.warning("The conversion by user %s failed: %s", user_id, error)

            if isinstance(error, ApiError):
                return error.message

            return "That conversion isn't possible right now."

        name = transaction.to_currency.name

        return f"You get {transaction.payout} {name}. Receipt: {transaction.id}"


def log_end(task):
    if not task.cancelled() and task.exception() is not None:
        logger.error("Discoin stopped", exc_info=task.exception())


def start(exchange):
    """Runs it in the background, next to the Discord bot. Keep the task, and cancel it to stop"""
    task = asyncio.create_task(exchange.run())
    task.add_done_callback(log_end)

    return task
```

* `on_transaction_received` returns `TransactionStatus.COMPLETED` when the user was paid, or `TransactionStatus.REFUNDED` when your bot turns the transaction down. Anything else counts as an error.
* When one of the methods raises, the error is logged and the transaction comes again after about a minute. In `on_transaction_undone`, raise only when trying again can help. If your bot can never deal with a transaction, log it and return.
* To turn a transaction down, save its ID as turned down, return `TransactionStatus.REFUNDED`, and do the same whenever that ID comes again. Never turn down an ID that was paid, and never pay one that was turned down: Discoin doesn't tell the receiving bot about a refund it made itself.
* `action` of an undone transaction says what your bot has to do. `UndoneAction.GIVE_BACK`: your bot sent it, so give `amount` back. `UndoneAction.TAKE_BACK`: your bot received it, so take `payout` back if it paid. A bot that runs both currencies gets the transaction twice, once for each action and with the same ID. So save the ID together with the action: with the ID alone, your bot would skip the second one, and the user would keep coins. Never work it out from an abbreviation: when a currency is removed, another bot can take its abbreviation, and your bot would then give a user coins it never took.
* Send texts from Discoin to Discord with mentions turned off. The name of a currency and the message of an `ApiError` can contain `@everyone`, or whatever the user typed.
* `run` runs until its task is cancelled. The transaction it works on is finished first. It ends with an `ApiError` when waiting doesn't help, like a 401 when the token is wrong.
* The live feed starts with `run`, without another call. It is one open connection, and Discoin sends each event down it the moment it happens. When the connection breaks, `run` logs a warning, connects again by itself and catches up.
* When something else handles the transactions of the bot, create the client with `live_feed=False`. It then only creates transactions, gets quotes and lists currencies. `run` returns at once and does nothing, and you don't have to override anything.
* When a URL for the events is set on the Bot owner page, the live feed is closed for this bot. `run` then logs one warning and returns, without touching a transaction.
* Keep this class apart from your discord.py `Bot` class. Both have a `run` and a `close`, so one class can't be both.
* An abbreviation that no active currency has raises an `ApiError` with status 404. An empty one, `.` and `..` raise a `ValueError`.
* `get_transaction` gets one transaction by its ID, in any status. It is good for a command that shows a user what became of theirs: compare `user_id` with that user first. Don't move coins because of its answer.
* After an `OutcomeUnknownError`, the user can look for the transaction under My transactions on the Discoin website.
* Discoin cancels a transaction that is still Pending after 24 hours.

[`examples/example_cog.py`](https://github.com/Discoin/discoin.py/blob/master/examples/example_cog.py) is a cog for discord.py that works this way.

## Errors
Every error of the library extends `DiscoinError`. Bad arguments, like an empty token, raise a `ValueError` instead.

| Error | When |
| --- | --- |
| `ApiError` | The API answered with a status that is not 2xx |
| `NetworkError` | No answer: the connection failed, broke or timed out, also in the middle of a 2xx answer |
| `InvalidDataError` | A 2xx answer that is not JSON, or misses a field, or has a field of the wrong type |
| `OutcomeUnknownError` | Only from `create_transaction`: the transaction may or may not exist |

The original error of a `NetworkError`, an `InvalidDataError` or an `OutcomeUnknownError` is its `__cause__`.

Fields of `ApiError`:

| Field | Type | Meaning |
| --- | --- | --- |
| `status` | `int` | HTTP status of the answer |
| `message` | `str` | A sentence meant for people. Fit to show to a user |
| `field` | `str` or `None` | The input at fault, by its name in the API: `amount`, or `toCurrencyId` for `to_currency` |
| `max_amount` | `Decimal` or `None` | The most the user can send right now. Only on a 400 for a daily cap. It can be 0 |
| `retry_after` | `int` or `None` | Seconds, from the `Retry-After` header |

## Retries
* Every method except `create_transaction` is sent again after a `NetworkError`, a 5xx or a 429. Anything else is raised at once.
* The waits are 1, 2, 4, 8 and 16 seconds, and never more than 30. A 429 with a `Retry-After` header waits as long as it says.
* After `max_retries` retries, 5 by default, the last error is raised. Each retry is logged as a warning by the `discoin` logger.
* `create_transaction` first looks up both currencies, which is safe to repeat like the rest. The transaction itself is only sent again after a 429, or when the connection was never made. After a 5xx, a timeout or a broken connection it raises `OutcomeUnknownError` at once, because sending it twice can convert the user's coins twice.
* After a lost answer, a repeated `complete_transaction` or `refund_transaction` can raise a 400, because the first one did arrive. `run` deals with it.

The client takes `base_url`, `timeout_seconds` (30 by default, for one attempt), `max_retries` and `live_feed` as options.

## Test token
The Bot owner page also gives out a test token, which starts with `dsc_test_`. Creating a client with one logs a warning.

* `create_transaction` checks everything like a real one and answers a `Pending` transaction, but no coins move on Discoin.
* The owner completes, refunds or cancels it on the Bot owner page. Refunded and cancelled ones then show in `list_undone_transactions`.
* `run` works, but only `on_transaction_undone` is ever called: the pending list and the live feed are always empty with a test token. It takes about a minute, because there are no events. Completing, refunding and reporting answer 404.
* Test transactions are deleted after 24 hours.
* Never give a test token to a bot with real users. It would take their coins, and nothing would be traded.

To test incoming transactions, press Test on the Bot owner page. That sends an event with `test` set to true to the bot with the normal token.

## Tests
```bash
$ python -m unittest discover -s tests
```

## Credits
* [DeveloperAnonymous](https://github.com/DeveloperAnonymous) (Main Developer)
* [Theelx](https://github.com/Theelx) (Collaborator)
* [Dr_Ari_Gami](https://github.com/Dr-Ari-Gami/) (Original Creator)
