from __future__ import annotations

from decimal import Decimal


class DiscoinError(Exception):
    """
    The base of every error of this library. Bad arguments raise a ``ValueError`` instead
    """


class ApiError(DiscoinError):
    """
    The API answered with a status that is not 2xx

    :ivar status: (``int``) The HTTP status of the answer
    :ivar message: (``str``) A sentence meant for people, fit to show to a user
    :ivar field: (``str | None``) The input at fault, like ``amount`` or ``toCurrencyId``
    :ivar max_amount: (``Decimal | None``) The most the user can send right now. Only on a 400 for a daily cap. It can be 0
    :ivar retry_after: (``int | None``) Seconds to wait, from the ``Retry-After`` header
    """

    def __init__(
        self,
        status: int,
        message: str,
        field: str | None = None,
        max_amount: Decimal | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(status, message, field, max_amount, retry_after)
        self.status = status
        self.message = message
        self.field = field
        self.max_amount = max_amount
        self.retry_after = retry_after

    def __str__(self) -> str:
        if self.field is None:
            return f"{self.message} (status {self.status})"

        return f"{self.message} (status {self.status}, field {self.field})"


class NetworkError(DiscoinError):
    """
    No answer: the connection failed, broke or timed out. The original error is its ``__cause__``
    """


class InvalidDataError(DiscoinError):
    """
    A 2xx answer is not JSON, or misses a field, or has a field of the wrong type
    """


class OutcomeUnknownError(DiscoinError):
    """
    `DiscoinClient.create_transaction` failed in a way that leaves open whether the transaction exists.
    Don't give the coins back and don't send it again. The error it stands for is its ``__cause__``
    """
