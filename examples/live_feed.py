"""
Prints every transaction of your bot live, without Discord.

WARNING: it completes real transactions and pays nobody. Use it with a bot that has no real users.
A real bot moves coins, see the README.

Set DISCOIN_TOKEN to the token of your bot, and start it with `python live_feed.py`. What you can try:

- Press Test on the Bot owner page. The library answers the test and logs it.
- Convert into one of the bot's currencies from another bot. RECEIVED appears at once.
- With a test token, send a transaction and cancel it on the Bot owner page. CANCELLED appears after
  about a minute, because a test token gets no events.

If the live feed is closed for the bot, the library warns about it, and the program ends.
"""

import asyncio
import contextlib
import logging
import os
import sys
from datetime import datetime

from discoin import DiscoinClient, TransactionStatus

TIME_FORMAT = "%H:%M:%S"


def show(text):
    print(f"{datetime.now().strftime(TIME_FORMAT)}  {text}", flush=True)


class LiveFeed(DiscoinClient):
    async def on_transaction_received(self, transaction):
        show(
            f"RECEIVED  {transaction.payout} {transaction.to_currency.abbreviation} "
            f"for user {transaction.user_id}, "
            f"from {transaction.amount} {transaction.from_currency.abbreviation}  {transaction.id}"
        )

        # A real bot pays the user before this
        return TransactionStatus.COMPLETED

    async def on_transaction_undone(self, transaction):
        show(
            f"{transaction.status.upper()}  "
            f"{transaction.amount} {transaction.from_currency.abbreviation} "
            f"to {transaction.payout} {transaction.to_currency.abbreviation} "
            f"of user {transaction.user_id}  {transaction.id}"
        )

    async def on_transaction_paid(self, transaction):
        show(
            f"PAID      {transaction.payout} to user {transaction.user_id}  {transaction.id}"
        )


async def main():
    options = {}

    # Another API than discoin.dev, for example your own
    if "DISCOIN_URL" in os.environ:
        options["base_url"] = os.environ["DISCOIN_URL"]

    async with LiveFeed(os.environ["DISCOIN_TOKEN"], **options) as feed:
        show("Listening for transactions. Press Ctrl+C to stop.")
        await feed.run()


if __name__ == "__main__":
    if "DISCOIN_TOKEN" not in os.environ:
        sys.exit("Set DISCOIN_TOKEN to the token of your bot first")

    # Shows what the library logs, from the info level on
    logging.basicConfig(
        stream=sys.stdout, format="%(asctime)s  %(message)s", datefmt=TIME_FORMAT
    )
    logging.getLogger("discoin").setLevel(logging.INFO)

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())

    show("Stopped.")
