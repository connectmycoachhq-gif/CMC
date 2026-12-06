"""Payment gateway (F-07).

ConnectMyCoach never stores card numbers. The site talks to a gateway with the same
shape as Stripe Connect's "separate charges and transfers" model:

  charge / authorize+capture  -> money from the family to the platform
  refund                      -> money back to the family
  transfer                    -> the coach's share, sent only after completion (F-18)

`SimulatedGateway` behaves like Stripe test mode with no network calls, so the whole
site can be run and tested end to end. `StripeGateway` is the production adapter.
"""
import secrets

from django.conf import settings


class PaymentError(Exception):
    pass


# Same test cards Stripe uses in test mode.
DECLINE_CARDS = {
    "4000000000000002": "Your card was declined. Please try another card.",
    "4000000000009995": "Your card has insufficient funds. Please try another card.",
}


def luhn_ok(number):
    digits = [int(d) for d in number]
    checksum = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return checksum % 10 == 0


def card_brand(number):
    if number.startswith("4"):
        return "Visa"
    if number[:2] in {"51", "52", "53", "54", "55"} or number[:2] == "22":
        return "Mastercard"
    if number[:2] in {"34", "37"}:
        return "Amex"
    if number.startswith("6"):
        return "Discover"
    return "Card"


class SimulatedGateway:
    name = "simulated"

    def _ref(self, prefix):
        return f"{prefix}_test_{secrets.token_hex(8)}"

    def tokenize(self, number, exp, cvc):
        """In production Stripe.js does this in the browser; the server never sees the number."""
        number = "".join(ch for ch in (number or "") if ch.isdigit())
        if len(number) < 13 or not luhn_ok(number):
            raise PaymentError("That card number doesn't look right. Please check it and try again.")
        if not exp or len("".join(ch for ch in exp if ch.isdigit())) not in (4, 6):
            raise PaymentError("Please enter the card's expiry date as MM/YY.")
        if not cvc or not cvc.strip().isdigit() or len(cvc.strip()) not in (3, 4):
            raise PaymentError("Please enter the 3 or 4 digit security code.")
        return {"token": f"pm_test_{number[-4:]}_{number[:6]}", "last4": number[-4:], "brand": card_brand(number), "_number": number}

    def _check(self, card):
        if card and card.get("_number") in DECLINE_CARDS:
            raise PaymentError(DECLINE_CARDS[card["_number"]])

    def charge(self, amount_cents, card, description=""):
        self._check(card)
        return self._ref("ch")

    def authorize(self, amount_cents, card, description=""):
        self._check(card)
        return self._ref("pi")

    def capture(self, auth_ref, amount_cents):
        return auth_ref

    def void(self, auth_ref):
        return auth_ref

    def refund(self, charge_ref, amount_cents):
        return self._ref("re")

    def transfer(self, connected_account_id, amount_cents, description=""):
        if not connected_account_id:
            raise PaymentError("Coach has no connected payout account")
        return self._ref("tr")

    def reverse_transfer(self, transfer_ref, amount_cents):
        """Take back part of a payout after a refund (Stripe: Transfer.create_reversal)."""
        if not transfer_ref:
            raise PaymentError("No payout to reverse")
        return self._ref("trr")

    def create_connected_account(self, coach):
        return f"acct_test_{secrets.token_hex(6)}"


class StripeGateway(SimulatedGateway):
    """Production adapter outline. Wire in the `stripe` package and Stripe.js Elements
    (PaymentElement) on the checkout page; then implement each method with:

      charge      -> stripe.PaymentIntent.create(amount, currency="usd", customer, payment_method, confirm=True)
      authorize   -> same with capture_method="manual" (request-to-book holds)
      capture     -> stripe.PaymentIntent.capture(id)
      void        -> stripe.PaymentIntent.cancel(id)
      refund      -> stripe.Refund.create(payment_intent=id, amount=...)
      transfer    -> stripe.Transfer.create(amount, currency="usd", destination=acct_id, transfer_group=booking)
      reverse_transfer -> stripe.Transfer.create_reversal(transfer_id, amount=...)
      onboarding  -> stripe.Account.create(type="express") + stripe.AccountLink.create(...)
    and verify webhooks (payment_intent.succeeded, account.updated) with STRIPE_WEBHOOK_SECRET.
    """

    name = "stripe"

    def __init__(self):
        raise PaymentError("Stripe is not wired up yet: set PAYMENTS_BACKEND=simulated or finish StripeGateway.")


def get_gateway():
    if settings.PAYMENTS_BACKEND == "stripe":
        return StripeGateway()
    return SimulatedGateway()
