"""Payment gateway: Stripe Connect direct charges (Dec 6 engineer summary, replaces the old F-07 flow).

ConnectMyCoach never stores card numbers and never holds the families' money:

  charge / authorize+capture -> a direct charge on the player's own connected account; the platform fee is
                                the charge's `application_fee_amount`, so Stripe moves it to the platform
  refund                     -> money back to the family, out of the player's Stripe balance; the platform
                                returns its share of the application fee at the same time
  transfer                   -> only for money the platform itself pays a player (the optional intro-call pay)

`SimulatedGateway` behaves like Stripe test mode with no network calls, so the whole site runs end to end.
`StripeGateway` is the production adapter outline: see its docstring for what to configure.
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

    def _account(self, account):
        if not account:
            raise PaymentError("This player can't take payments yet. Please try again later.")

    # ----- direct charges on the player's connected account -----
    def charge(self, amount_cents, card, description="", account=None, application_fee_cents=0):
        self._account(account)
        if application_fee_cents < 0 or application_fee_cents > amount_cents:
            raise PaymentError("The platform fee must be between zero and the charge.")
        self._check(card)
        return self._ref("ch")

    def authorize(self, amount_cents, card, description="", account=None, application_fee_cents=0):
        self._account(account)
        self._check(card)
        return self._ref("pi")

    def capture(self, auth_ref, amount_cents, account=None, application_fee_cents=None):
        return auth_ref

    def void(self, auth_ref, account=None):
        return auth_ref

    def refund(self, charge_ref, amount_cents, account=None, application_fee_refund_cents=0):
        return self._ref("re")

    # ----- money the platform itself moves -----
    def platform_charge(self, amount_cents, card, description=""):
        """A charge to ConnectMyCoach itself (e.g. a screening fee when the player pays for their check)."""
        self._check(card)
        return self._ref("ch")

    def transfer(self, connected_account_id, amount_cents, description=""):
        if not connected_account_id:
            raise PaymentError("The player has no connected Stripe account")
        return self._ref("tr")

    # ----- onboarding -----
    def create_connected_account(self, user, account_type="standard"):
        return f"acct_test_{secrets.token_hex(6)}"

    def onboarding_url(self, account_id, return_url):
        """Where the player finishes Stripe onboarding. Test mode has no external page."""
        return None

    def account_status(self, account_id):
        return {"charges_enabled": bool(account_id)}


class StripeGateway(SimulatedGateway):
    """Production adapter outline (not connected). To finish it, install `stripe`, set STRIPE_SECRET_KEY,
    STRIPE_PUBLISHABLE_KEY and STRIPE_WEBHOOK_SECRET, add Stripe.js PaymentElement to the checkout pages, and implement:

      charge     -> stripe.PaymentIntent.create(amount, currency="usd", payment_method, confirm=True,
                    application_fee_amount=fee, stripe_account=acct)              # direct charge
      authorize  -> same with capture_method="manual" (request-to-book holds)
      capture    -> stripe.PaymentIntent.capture(id, stripe_account=acct)
      void       -> stripe.PaymentIntent.cancel(id, stripe_account=acct)
      refund     -> stripe.Refund.create(payment_intent=id, amount=A, stripe_account=acct), then
                    stripe.ApplicationFee.create_refund(fee_id, amount=application_fee_refund_cents)
      platform_charge -> stripe.PaymentIntent.create(...) on the platform account
      transfer   -> stripe.Transfer.create(amount, currency="usd", destination=acct)  # confirm Standard-account support
      onboarding -> stripe.Account.create(type=SiteSettings.stripe_account_type) + stripe.AccountLink.create(...)
    Card payment methods and customers live on the platform; clone them to the connected account
    (stripe.PaymentMethod.create(customer=..., payment_method=..., stripe_account=acct)) before each direct charge.
    Webhooks to handle: payment_intent.succeeded / payment_failed, charge.refunded, account.updated
    (charges_enabled), and read the real Stripe fee from the balance transaction to reconcile the processing estimate.
    """

    name = "stripe"

    def __init__(self):
        raise PaymentError("Stripe is not wired up yet: set PAYMENTS_BACKEND=simulated or finish StripeGateway.")


def get_gateway():
    if settings.PAYMENTS_BACKEND == "stripe":
        return StripeGateway()
    return SimulatedGateway()
