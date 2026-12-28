#############
API Reference
#############

|

Client
------

.. autosummary::
   :toctree: stubs

   discoin.DiscoinClient
   discoin.DiscoinClient.run
   discoin.DiscoinClient.on_transaction_received
   discoin.DiscoinClient.on_transaction_undone
   discoin.DiscoinClient.on_transaction_paid
   discoin.DiscoinClient.create_transaction
   discoin.DiscoinClient.get_transaction
   discoin.DiscoinClient.get_quote
   discoin.DiscoinClient.list_currencies
   discoin.DiscoinClient.get_currency
   discoin.DiscoinClient.close

|

What run does by itself
-----------------------

These are the requests behind ``run``, for bots that need something else.

.. autosummary::
   :toctree: stubs

   discoin.DiscoinClient.list_pending_transactions
   discoin.DiscoinClient.complete_transaction
   discoin.DiscoinClient.refund_transaction
   discoin.DiscoinClient.list_undone_transactions
   discoin.DiscoinClient.mark_transaction_handled

|

Models
------

.. autosummary::
   :toctree: stubs

   discoin.Transaction
   discoin.UndoneTransaction
   discoin.EventTransaction
   discoin.TransactionEvent
   discoin.Trigger
   discoin.Currency
   discoin.CurrencyLabel

|

Constants
---------

.. autosummary::
   :toctree: stubs

   discoin.TransactionStatus
   discoin.UndoneAction
   discoin.EventName
   discoin.TriggerKind

|

Errors
------

.. autosummary::
   :toctree: stubs

   discoin.DiscoinError
   discoin.ApiError
   discoin.NetworkError
   discoin.InvalidDataError
   discoin.OutcomeUnknownError
