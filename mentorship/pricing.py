"""Mentorship money maths (F-29, Dec 6). Server-side only: prices come from Settings or the mentor's film-review
package, never from the browser.

Every payment is a Stripe direct charge on the mentor's own connected account with a platform fee of 40%
(Settings) as the application fee. By default card processing comes out of the mentor's share, which is what
the Dec 6 figures assume: a $199 4-call plan pays the mentor about $28 a call and a $349 8-call plan about $25.
The owner can switch mentorship to the training rule (processing out of the platform fee) in Settings.
"""
from decimal import ROUND_HALF_UP, Decimal

from bookings.pricing import processing_fee, refund_split
from core.models import SiteSettings


def _round(value):
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def split(price_cents, commission_pct):
    """(commission_cents, mentor_earnings_cents) for a price at a commission percentage."""
    if price_cents < 0:
        raise ValueError("Price can't be negative")
    commission = _round(Decimal(price_cents) * Decimal(commission_pct) / 100)
    return commission, price_cents - commission


def direct_split(price_cents, site=None):
    """Everything a mentorship charge needs: the commission, the receipt lines and the application fee."""
    site = site or SiteSettings.get()
    pct = Decimal(site.mentor_commission_pct)
    commission, earnings = split(price_cents, pct)
    proc = processing_fee(price_cents, site)
    from_platform = site.mentor_processing_from == SiteSettings.ProcessingFrom.PLATFORM
    platform_fee = max(commission - proc, 0) if from_platform else commission
    return {
        "price_cents": price_cents,
        "commission_pct": pct,
        "commission_cents": commission,
        "mentor_earnings_cents": earnings,
        "processing_fee_cents": proc,
        "platform_fee_cents": platform_fee,
        "application_fee_cents": platform_fee,
        "processing_from_platform": from_platform,
        "mentor_net_cents": price_cents - platform_fee - proc,
    }


def quote(package, site=None):
    q = direct_split(package.price_cents, site)
    if package.calls:
        q["per_call_cents"] = q["mentor_net_cents"] // package.calls
    return q


def refund_amounts(obj, amount, fee_refunded=0):
    """(application_fee_refund, processing_credit, mentor_cost) for a refund on a booking or plan.

    The platform returns its proportional share of the application fee. Under the training rule it also
    covers the processing Stripe keeps (as processing credit when the fee left can't); under the default
    mentorship rule processing stays with the mentor's share.
    """
    proc = obj.processing_fee_cents if obj.processing_from_platform else 0
    return refund_split(obj.price_cents, obj.platform_fee_cents, proc, obj.application_fee_cents - fee_refunded, amount)


def dollars(cents):
    return f"${cents / 100:,.2f}"
