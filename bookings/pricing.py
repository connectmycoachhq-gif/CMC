"""Training prices and the direct-charge split (Dec 6 engineer summary).

Every payment is a Stripe direct charge on the player's own connected account. The family sees one all-in
total; receipts and school records itemize the player's rate, the platform fee and Stripe processing.
Stripe's processing fee comes out of the platform's cut (gross-up), never the player's rate: the player
always receives their full rate.

Prices are a formula from each player's own rate; only the top package price is fixed (owner settings):
  single price   = rate / 80%, rounded up to a whole dollar                    $60 rate -> $75
  package rate   = rate x 75%                                                  $60 rate -> $45 a session
  small pack     = 5 x single less 12%, rounded to the nearest price ending in 9   -> $329 (player $225)
  top package    = $599 fixed; sessions = $599 / (single less 20%), rounded         -> 10 sessions (player $450)
  platform fee   = price - player's share - Stripe processing (2.9% + 30c)          -> $12.52 / $94.16 / $131.33
Packs are for 60-minute 1-on-1 sessions; other lengths and sibling sessions are sold singly.
"""
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from core.models import SiteSettings

ONE = Decimal("1")


def _site(site):
    return site or SiteSettings.get()


def processing_fee(amount_cents, site=None):
    """Stripe's card fee on a charge (estimate from Settings; reconciled against Stripe in production)."""
    if amount_cents <= 0:
        return 0
    site = _site(site)
    pct = (Decimal(amount_cents) * site.processing_fee_pct / 100).quantize(ONE, ROUND_HALF_UP)
    return int(pct) + site.processing_fee_fixed_cents


def family_price(rate_cents, site=None):
    """Single-session price for a player's rate, rounded up to a whole dollar."""
    site = _site(site)
    dollars = (Decimal(rate_cents) / (site.single_player_share_pct / 100) / 100).quantize(ONE, ROUND_CEILING)
    return int(dollars) * 100


def package_rate(rate_cents, site=None):
    """What the player receives per session inside a pack."""
    site = _site(site)
    return int((Decimal(rate_cents) * site.package_rate_pct / 100).quantize(ONE, ROUND_HALF_UP))


def charm_price(cents):
    """The nearest whole-dollar price ending in 9: $330 -> $329, $336 -> $339."""
    tens = int((Decimal(cents) / 1000).quantize(ONE, ROUND_HALF_UP))
    return max(tens * 1000 - 100, 900)


@dataclass
class Split:
    total_cents: int  # what the family pays, all in
    player_cents: int  # the player's rate or pack share: always paid in full
    fee_cents: int  # platform fee (receipt line)
    processing_cents: int  # Stripe processing (receipt line), out of the platform's cut
    credit_cents: int = 0  # processing credit repaid to the player out of the platform fee

    @property
    def application_fee_cents(self):
        """The application fee actually set on the charge."""
        return self.fee_cents - self.credit_cents

    @property
    def player_receives_cents(self):
        return self.player_cents + self.credit_cents


def split(total_cents, player_cents, site=None, credit_cents=0):
    """Gross-up: the platform fee is whatever is left after the player's full share and Stripe's fee."""
    proc = processing_fee(total_cents, site)
    fee = total_cents - player_cents - proc
    if fee < 0:
        raise ValueError("The price doesn't cover the player's share and card processing.")
    used = min(max(int(credit_cents or 0), 0), fee)
    return Split(total_cents, player_cents, fee, proc, used)


def single_split(rate_cents, site=None, credit_cents=0):
    return split(family_price(rate_cents, site), rate_cents, site, credit_cents)


@dataclass
class PackSpec:
    kind: str  # "small" or "top"
    sessions: int
    total_cents: int
    player_share_cents: int
    single_cents: int

    @property
    def per_session_cents(self):
        return self.total_cents // self.sessions

    @property
    def discount_pct(self):
        full = self.single_cents * self.sessions
        return round(100 * (full - self.total_cents) / full) if full else 0


def pack_specs(rate_cents, site=None):
    """The packs a player with this 60-minute 1-on-1 rate sells: a small pack and the fixed-price top package."""
    site = _site(site)
    if not rate_cents:
        return []
    single = family_price(rate_cents, site)
    prate = package_rate(rate_cents, site)
    out = []
    n = site.small_pack_sessions
    small_total = charm_price(int(Decimal(single * n) * (100 - site.small_pack_discount_pct) / 100))
    if small_total < single * n and small_total > n * prate + processing_fee(small_total, site):
        out.append(PackSpec("small", n, small_total, n * prate, single))
    top_price = site.top_package_price_cents
    per = Decimal(single) * (100 - site.top_package_discount_pct) / 100
    top_n = min(int((Decimal(top_price) / per).quantize(ONE, ROUND_HALF_UP)), site.top_package_max_sessions) if per else 0
    small_per = out[0].per_session_cents if out else single
    if (top_n >= max(site.top_package_min_sessions, n + 1) and top_price // top_n < small_per
            and top_price > top_n * prate + processing_fee(top_price, site)):
        out.append(PackSpec("top", top_n, top_price, top_n * prate, single))
    return out


def refund_split(charged_cents, fee_cents, processing_cents, application_fee_left_cents, refund_cents):
    """How a refund of `refund_cents` on a direct charge is funded.

    The family gets `refund_cents` back from the player's Stripe balance. The platform returns its
    proportional share of the price (platform fee plus the processing it covered) as an application-fee
    refund. Stripe keeps its processing fee on refunds, so whatever the remaining application fee can't
    cover becomes processing credit the platform owes the player (repaid out of later platform fees).
    Returns (application_fee_refund_cents, processing_credit_cents, player_cost_cents).
    """
    if refund_cents <= 0 or charged_cents <= 0:
        return 0, 0, 0
    share = (Decimal(fee_cents + processing_cents) * refund_cents / charged_cents).quantize(ONE, ROUND_HALF_UP)
    fee_back = min(int(share), max(application_fee_left_cents, 0))
    credit = int(share) - fee_back
    player_cost = refund_cents - fee_back - credit
    return fee_back, credit, player_cost


def dollars(cents):
    return f"${cents / 100:,.2f}"
