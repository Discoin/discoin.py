class TransactionStatus:
    """
    The known values of ``Transaction.status``. They are plain strings, and the API can add values later

    ``PENDING``: waiting for the receiving bot

    ``COMPLETED``: the receiving bot paid

    ``REFUNDED``: the receiving bot turned it down

    ``CANCELLED``: Discoin cancelled it while it was Pending

    ``REVERSED``: Discoin undid it after it was Completed
    """

    PENDING = "Pending"
    COMPLETED = "Completed"
    REFUNDED = "Refunded"
    CANCELLED = "Cancelled"
    REVERSED = "Reversed"


class EventName:
    """
    The known values of ``TransactionEvent.event``. They are plain strings, and the API can add values later

    For the receiving bot, which runs the currency a transaction goes to:

    ``CREATED``: a user converted into its currency

    ``CANCELLED``: the transaction became Cancelled

    ``REVERSED``: the transaction became Reversed

    For the sending bot, which runs the currency a transaction comes from:

    ``SENT_COMPLETED``: the receiving bot completed it

    ``SENT_REFUNDED``: the receiving bot refunded it

    ``SENT_CANCELLED``: the transaction became Cancelled

    ``SENT_REVERSED``: the transaction became Reversed

    A bot that runs both currencies gets the events of both sides
    """

    CREATED = "transaction.created"
    CANCELLED = "transaction.cancelled"
    REVERSED = "transaction.reversed"
    SENT_COMPLETED = "transaction.sent.completed"
    SENT_REFUNDED = "transaction.sent.refunded"
    SENT_CANCELLED = "transaction.sent.cancelled"
    SENT_REVERSED = "transaction.sent.reversed"


class TriggerKind:
    """
    The known values of ``Trigger.kind``. They are plain strings, and the API can add values later

    ``ADMINS``: the Discoin admins blocked the user

    ``OWNER``: the owner of a bot blocked the user
    """

    ADMINS = "admins"
    OWNER = "owner"


class UndoneAction:
    """
    The values of ``UndoneTransaction.action``: what the bot does for an undone transaction. They are plain strings

    ``GIVE_BACK``: the bot sent the transaction. Give ``amount`` back to the user

    ``TAKE_BACK``: the bot received the transaction. Take ``payout`` back from the user, if the bot paid it
    """

    GIVE_BACK = "GiveBack"
    TAKE_BACK = "TakeBack"
