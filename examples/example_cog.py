# This example needs discord.py 2.x
#
# `live_feed.py` is a shorter example that runs without Discord.
import asyncio
import logging
from decimal import Decimal

import discord
from discord.ext import commands

from discoin import (
    ApiError,
    DiscoinClient,
    DiscoinError,
    OutcomeUnknownError,
    TransactionStatus,
)

TOKEN = "XXXXXXXXXXXXXXX"
# The abbreviation of your currency, in capitals. Change it here too when you change it on the Bot owner page
OWN_CURRENCY = "{YOUR CURRENCY CODE}"
# For messages with a text from Discoin. It can hold what a user typed, or a currency that its owner called `@everyone`
NO_PINGS = discord.AllowedMentions.none()

logger = logging.getLogger(__name__)


class Exchange(DiscoinClient):
    """Says what your bot does with a transaction. `run` calls these methods, and tells Discoin what your bot did"""

    def __init__(self, bot):
        # Initializes Discoin
        super().__init__(TOKEN)
        self.bot = bot

    async def on_transaction_received(self, transaction):
        """
        Called when a user converted into your currency, one transaction at a time.
        When it raises, the transaction comes again after about a minute.

        `id` = The ID or receipt of the transaction (`str`)
        `user_id` = The Discord ID of the user who requested the transaction (`str`)
        `from_currency` = The label of the currency that the transaction is coming from (`CurrencyLabel`)
        `to_currency` = The label of the currency that the transaction is going to (`CurrencyLabel`)
        `from_currency_id` = The ID of the currency that the transaction is coming from (`str`)
        `to_currency_id` = The ID of the currency that the transaction is going to (`str`)
        `amount` = The original amount of the transaction (`Decimal`)
        `payout` = The amount calculated to its final destination (`Decimal`)
        `status` = The status of the transaction, see `TransactionStatus` (`str`)
        `submitted_at` = When the transaction was submitted, in UTC (`datetime`)
        `handled_at` = When the transaction left `Pending`, in UTC, or `None` (`datetime`)
        """
        # WARNING! At this point, you will have to add `transaction.payout` into the user's balance.
        # The same transaction can come here more than once. In one database transaction:
        #   1. Skip the rest if `transaction.id` was saved as paid before, or as undone before with any action
        #   2. Add the coins
        #   3. Save that `transaction.id` was paid

        await self.notify(
            transaction.user_id,
            f"Your transfer from {transaction.from_currency.name} has just been processed!\n"
            f"`{transaction.payout}` has been added to your account.\n"
            f"Here is your receipt: `{transaction.id}`",
        )

        # The user was paid. `TransactionStatus.REFUNDED` turns the transaction down instead, and the other bot gives the coins back.
        # If you turn one down, save its ID and turn it down again when it comes back. Never pay one that you turned down
        return TransactionStatus.COMPLETED

    async def on_transaction_undone(self, transaction):
        """
        Called when a transaction was refunded, cancelled or reversed, sent by your bot or to your bot.
        When it returns, the transaction does not come again. When it raises, it comes again after about a minute.
        Raise only when trying again can help. If your bot can never deal with a transaction, log it and return.
        """
        # WARNING! At this point, in one database transaction:
        #   1. Skip the rest if `transaction.id` was saved as undone before with the same `transaction.action`
        #   2. If `transaction.action` is `UndoneAction.GIVE_BACK`, your bot sent it:
        #      add `transaction.amount` back into the user's balance
        #   3. If `transaction.action` is `UndoneAction.TAKE_BACK`, your bot received it:
        #      take `transaction.payout` back from the user's balance, if `transaction.id` was saved as paid
        #   4. Save that `transaction.id` was undone with `transaction.action`
        # A bot that runs both currencies gets the same ID once for each action, so the ID alone is not enough
        logger.info("Transaction %s is now %s", transaction.id, transaction.status)

    async def on_transaction_paid(self, transaction):
        """
        Called when the other bot paid the user of a transaction that your bot sent. This moves no coins.
        The transaction has the IDs of its currencies, but not their labels (`EventTransaction`).
        """
        await self.notify(
            transaction.user_id, f"Your transfer `{transaction.id}` was paid"
        )

    async def notify(self, user_id, text):
        try:
            # `get_user` reads the cache, which is empty until the bot is ready
            user = await self.bot.fetch_user(int(user_id))
            await user.send(text)
        except discord.HTTPException as error:
            # A user with closed DMs makes `send` raise, and a transaction whose method raises comes back
            logger.warning("User %s was not notified: %s", user_id, error)


def log_end(task):
    """Logs the error that ended `run`. A 401 means the token is wrong"""
    if not task.cancelled() and task.exception() is not None:
        logger.error("Discoin stopped", exc_info=task.exception())


class Economy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.exchange = Exchange(bot)
        self.run_task = None

    async def cog_load(self):
        # Starts the background task, with the live feed. It also catches up on what happened while the bot was offline
        self.run_task = asyncio.create_task(self.exchange.run())
        self.run_task.add_done_callback(log_end)

    async def cog_unload(self):
        self.run_task.cancel()
        # The transaction it works on is finished first, and that still needs the client
        await asyncio.gather(self.run_task, return_exceptions=True)
        # Closes the connections
        await self.exchange.close()

    @commands.group(invoke_without_command=True)
    async def transfer(self, ctx, amount: Decimal, to: str):
        """Transfer currency to another bot that supports discoin"""
        if amount <= 0:
            # Removing a negative amount would give coins away
            await ctx.send("The amount must be above 0")

            return

        # At this point, make sure the user has enough balance, and remove `amount` from it

        try:
            # The currency code can be in any case
            transaction = await self.exchange.create_transaction(
                user_id=str(ctx.author.id),
                from_currency=OWN_CURRENCY,
                to_currency=to,
                amount=amount,
            )
        except asyncio.CancelledError:
            logger.error("Check the transfer of %s by %s", amount, ctx.author.id)
            raise
        except OutcomeUnknownError as error:
            # The transaction may exist, so the coins stay removed and it is not sent again
            logger.error(
                "Check the transfer of %s by %s: %s", amount, ctx.author.id, error
            )
            await ctx.send("Your transfer is being checked")

            return
        except (DiscoinError, ValueError) as error:
            # Nothing was created. At this point, add `amount` back into the user's balance

            logger.warning("The transfer by %s failed: %s", ctx.author.id, error)

            if isinstance(error, ApiError):
                # Says what is wrong, also when no currency has that code
                await ctx.send(error.message, allowed_mentions=NO_PINGS)
            else:
                await ctx.send("That transfer isn't possible right now")

            return

        await ctx.send(
            f"Your transfer to {transaction.to_currency.name} is on its way!\n"
            f"You will be getting `{transaction.payout} {transaction.to_currency.abbreviation}`\n"
            f"Here is your receipt: `{transaction.id}`",
            allowed_mentions=NO_PINGS,
        )

    @transfer.command()
    async def rates(self, ctx):
        """Show the change in value of every Discoin currency over 24 hours"""
        try:
            currencies = await self.exchange.list_currencies()
        except DiscoinError as error:
            logger.error("The currencies can't be listed: %s", error)
            await ctx.send("Discoin can't be reached right now")

            return

        lines = [
            f"{currency.name} (`{currency.abbreviation}`): {currency.change_24h:+.2%}"
            for currency in currencies
        ]
        await ctx.send("\n".join(lines), allowed_mentions=NO_PINGS)


async def setup(bot):
    await bot.add_cog(Economy(bot))
