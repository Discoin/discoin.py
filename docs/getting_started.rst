Getting Started
===============

Installing *discoin.py*
-----------------------

*discoin.py* needs Python 3.10 or later. Install it with pip

::

    $ pip install discoin

For faster requests, install it with speedups

::

    $ pip install discoin[speedups]

|

Creating a client
-----------------

The client needs the token of your bot, which you get from the Bot owner
page on Discoin. The token identifies the bot, so one client is enough
for a bot with several currencies

.. code:: py

    import asyncio

    from discoin import DiscoinClient

    async def main():
        async with DiscoinClient("<TOKEN>") as client:
            for currency in await client.list_currencies():
                print(currency.abbreviation, currency.name)

    asyncio.run(main())

``async with`` closes the client when the block ends. A bot that keeps
its client calls ``await client.close()`` when it stops. The client can
be created before the event loop runs, and many tasks can use it at once.

===================  ===========================  ==============================
Option               Default                      Meaning
===================  ===========================  ==============================
``base_url``         ``https://discoin.dev/api``  Where the API is
``timeout_seconds``  30                           The limit for one attempt of a
                                                  request
``max_retries``      5                            How many times a failed
                                                  request is sent again. 0 turns
                                                  retries off
``live_feed``        ``True``                     Whether this client handles
                                                  the transactions of the bot
===================  ===========================  ==============================

- Methods take the abbreviation of a currency, like ``OAT``, in any case.
  The client looks up its ID on every call, so a renamed currency never
  gets the coins of another one.
- An abbreviation that no active currency has raises an ``ApiError`` with
  status 404. An empty one, ``.`` and ``..`` raise a ``ValueError``.
- IDs are strings, the Discord user ID too. In discord.py, that is
  ``str(ctx.author.id)``.
- Amounts are ``Decimal``, and the methods take no other type. Make one
  from text, like ``Decimal("12.5")``. ``Decimal(0.1)`` has the rounding
  error of the float.
- Statuses, actions and event names are plain strings.
  ``TransactionStatus``, ``UndoneAction``, ``EventName`` and
  ``TriggerKind`` have the known values, and the API
  can add others later.

|

Life of a transaction
---------------------

A transaction converts an ``amount`` of one currency into a ``payout``
in another, for one Discord user. The sending bot runs the currency it
comes from, and the receiving bot runs the currency it goes to. One bot
can be both.

1. The sending bot takes ``amount`` coins from the user and creates the
   transaction. It is ``Pending``.
2. The receiving bot gives the user ``payout`` coins and marks it
   ``Completed``. If it can't pay, it marks it ``Refunded``.

=============  =============================  =============================
Status         Receiving bot                  Sending bot
=============  =============================  =============================
``Pending``    Pays ``payout``, then          Waits
               completes it
``Completed``  Done                           Done. An event tells it
``Refunded``   Done                           Gives ``amount`` back
``Cancelled``  Doesn't pay. If it already     Gives ``amount`` back
               paid, takes ``payout`` back
``Reversed``   Takes ``payout`` back          Gives ``amount`` back
=============  =============================  =============================

Discoin cancels a transaction when it is still ``Pending`` after 24
hours, when the user is blocked, or when a currency or bot is
deactivated or removed. It reverses a ``Completed`` transaction when the
user is blocked and their past transactions are undone.

|

Sending a transaction
---------------------

.. code:: py

    from decimal import Decimal

    payout = await client.get_quote("OAT", "TKT", Decimal("12.5"))

    transaction = await client.create_transaction(
        user_id="<DISCORD USER ID>",
        from_currency="OAT",
        to_currency="TKT",
        amount=Decimal("12.5"),
    )

``from_currency`` is one of your bot's own currencies. The quote is what the conversion would pay right now. The rate moves
with every trade, so the real ``payout`` can differ.

Take the coins from the user before the call. What to do when it fails
depends on the error:

==================================  ==========================================
Error                               Meaning
==================================  ==========================================
``ApiError``                        Nothing was created. Give the coins back,
                                    and show ``error.message`` to the user
``NetworkError``                    Nothing was created, because the
                                    transaction was never sent. Give the coins
                                    back
``ValueError``, ``TypeError``       A bad argument, and nothing was created.
                                    Give the coins back
``OutcomeUnknownError``             The transaction may exist. Keep the coins,
                                    don't send it again, and check it by hand
==================================  ==========================================

The API can't recognize a repeated request, and sending it twice can
convert the coins twice. That is why the client doesn't try again after
a lost answer. A call that is cancelled counts as an
``OutcomeUnknownError`` too.

``transaction.id`` is the user's receipt. ``get_transaction`` gets the
transaction again by that ID, in any status, for a command that shows a
user what became of theirs. Compare ``user_id`` with that user first.
Don't move coins because of its answer

.. code:: py

    transaction = await client.get_transaction("<TRANSACTION ID>")

On a daily cap, ``error.max_amount`` is the most the user can send right
now. ``error.field`` names the input by its name in the API, so
``toCurrencyId`` stands for ``to_currency``.

|

Receiving transactions
----------------------

Make your own class from ``DiscoinClient``, override what happens to a
transaction, and call ``run``

.. code:: py

    from discoin import DiscoinClient, TransactionStatus

    class Exchange(DiscoinClient):
        async def on_transaction_received(self, transaction):
            print("pay", transaction.user_id, transaction.payout)

            return TransactionStatus.COMPLETED

        async def on_transaction_undone(self, transaction):
            print("undo", transaction.id, transaction.status)

        async def on_transaction_paid(self, transaction):
            print("paid by the other bot", transaction.id)

    exchange = Exchange("<TOKEN>")

    await exchange.run()

===========================  ==============================================
Method                       When
===========================  ==============================================
``on_transaction_received``  A user converted into one of the bot's
                             currencies. Give them ``payout``, and return
                             ``TransactionStatus.COMPLETED``. To turn it
                             down, return ``TransactionStatus.REFUNDED``
``on_transaction_undone``    A transaction on either side was ``Refunded``,
                             ``Cancelled`` or ``Reversed``. Give back and
                             take back coins
``on_transaction_paid``      Optional. The other bot paid the user of a
                             transaction this bot sent. It moves no coins,
                             and is good for a message to the user
===========================  ==============================================

- ``run`` needs the first two methods, and raises a
  ``NotImplementedError`` without them. Everything else works on a plain
  ``DiscoinClient`` too.
- ``run`` starts the live feed of the bot's events, without another call.
  It is one open connection, and Discoin sends each event down it the
  moment it happens. When the connection breaks, ``run`` logs a warning
  and connects again by itself.
- ``run`` hands over the transactions that wait for the bot and the ones
  that were undone, one at a time. It looks for them each time it connects,
  and when an event says that something happened. So a bot that was offline
  catches up by itself.
- When a method raises, the error is logged and the transaction comes
  again after about a minute. An
  answer from ``on_transaction_received`` that is neither of the two, no
  answer included, counts as an error too.
- In ``on_transaction_undone``, raise only when trying again can help.
  Discoin lists the oldest 100 and has no pages, so a transaction that
  always raises stays at the front. If the bot can never deal with one,
  log it and return.
- ``action`` of an undone transaction says what the bot has to do. On
  ``UndoneAction.GIVE_BACK``, give ``amount`` back to the user. On
  ``UndoneAction.TAKE_BACK``, take ``payout`` back, if the bot paid it.
  Never work it out from an abbreviation: when a currency is removed,
  another bot can take its abbreviation.
- A bot that runs both currencies gets an undone transaction twice, once
  for each action and with the same ID.
- ``on_transaction_paid`` gets the IDs of the currencies, and not their
  labels.
- Send texts from Discoin to Discord with mentions turned off. The name of
  a currency and the message of an ``ApiError`` can contain ``@everyone``,
  or whatever the user typed.

Keep this class apart from your discord.py ``Bot`` class. Both have a
``run`` and a ``close``, so one class can't be both.

``run`` works until its task is cancelled, so give it a task of its own.
Call it once per bot. When the task is cancelled while a method of the
bot runs, that method finishes, and Discoin is told about it first.
Failed requests are logged and tried again. ``run`` only raises when
waiting doesn't help, like an ``ApiError`` with status 401 when the token
is wrong.

**When something else handles the transactions**

Only one thing may handle the transactions of a bot, or users get paid
twice.

- Create the client with ``live_feed=False`` when something else handles
  them. It then only creates transactions, gets quotes and lists
  currencies. ``run`` returns at once and does nothing, and there is
  nothing to override.
- When a URL for the events is set on the Bot owner page, the live feed is
  closed for this bot. ``run`` then logs one warning and returns, without
  touching a transaction.

|

Keeping coins right
-------------------

1. Save the transaction ID in the same database transaction that moves
   the coins, and check it first. Discoin can hand a bot the same
   transaction twice. So never pay an ID that was paid or undone before,
   and never do the same action twice for one ID.
2. Move coins only in ``on_transaction_received`` and
   ``on_transaction_undone``, and when a user starts a conversion. Never
   in ``on_transaction_paid``.
3. Let only one thing handle the transactions of a bot. That is one
   ``run``, or something else and no ``run``.

For an undone transaction, save the ID together with the action. With the
ID alone, a bot that runs both currencies would skip the second action,
and the user would keep coins.

A bot that turns a transaction down saves its ID as turned down, and
turns it down again whenever it comes back. Never turn down an ID that
was paid, and never pay one that was turned down: Discoin doesn't tell
the receiving bot about a refund it made itself.

The `README <https://github.com/Discoin/discoin.py#using-it-in-a-bot>`__
has a full example that follows these rules.

|

Without run
-----------

``run`` uses other methods of the client, which are public for bots that
need something else: ``list_pending_transactions``,
``complete_transaction``, ``refund_transaction``,
``list_undone_transactions`` and ``mark_transaction_handled``. The events
of the live feed only come through ``run``. Discoin writes one for each
side of a transaction

=============  ==============================  ===============================
Goes to        Event                           When
=============  ==============================  ===============================
Receiving bot  ``transaction.created``         A user converted into its
                                               currency
Receiving bot  ``transaction.cancelled``       It became ``Cancelled``
Receiving bot  ``transaction.reversed``        It became ``Reversed``
Sending bot    ``transaction.sent.completed``  The receiving bot completed it
Sending bot    ``transaction.sent.refunded``   The receiving bot refunded it
Sending bot    ``transaction.sent.cancelled``  It became ``Cancelled``
Sending bot    ``transaction.sent.reversed``   It became ``Reversed``
=============  ==============================  ===============================

``EventName`` has a constant for each. A bot that runs both currencies
gets the events of both sides. An event can be missed and the lists of
pending and undone transactions can't, so move coins for what is on the
lists, never for an event.

|

Errors and retries
------------------

Every error of the library extends ``DiscoinError``, and is listed in the
:doc:`api_reference/index`. Bad arguments raise a ``ValueError`` instead.

Every request except the one that creates a transaction is sent again after a
``NetworkError``, a 5xx or a 429. The waits are 1, 2, 4, 8 and 16
seconds, and never more than 30. A 429 with a ``Retry-After`` header
waits as long as it says. After ``max_retries`` retries, the last error
is raised.

Each retry is logged as a warning. All logs of the library come from the
``discoin`` logger.

|

Trying it without coins
-----------------------

The Bot owner page also gives out a test token, which starts with
``dsc_test_``. The client logs a warning when it is created with one.

- ``create_transaction`` checks everything like a real one and answers a
  ``Pending`` transaction, but no coins move on Discoin.
- You complete, refund or cancel it on the Bot owner page. Refunded and
  cancelled ones then show in ``list_undone_transactions``.
- ``run`` works, but only ``on_transaction_undone`` is ever called: the
  pending list and the live feed are always empty with a test token. It
  takes about a minute, because there are no events.
  Completing, refunding and reporting answer 404.
- Test transactions are deleted after 24 hours.
- Never give a test token to a bot with real users. It would take their
  coins, and nothing would be traded.

To test incoming transactions, press Test on the Bot owner page. That
sends an event with ``test`` set to ``True`` to the bot with the normal
token.

|

Examples
--------

`live_feed.py <https://github.com/Discoin/discoin.py/blob/master/examples/live_feed.py>`__
runs on its own, without Discord, and prints every transaction of your
bot as it happens. Start it with the token of your bot in the environment
variable ``DISCOIN_TOKEN``. It completes real transactions and pays
nobody, so use it with a bot that has no real users.

`example_cog.py <https://github.com/Discoin/discoin.py/blob/master/examples/example_cog.py>`__
is a cog for discord.py, with a command to send a transaction.
