"""Mentorship money maths. Server-side only: prices come from the mentor's package, never from the browser.

Example at the default 30% commission: a $100 package -> family pays $100, platform keeps $30, mentor earns $70.
Card processing (e.g. 2.9% + 30c) is recorded separately and paid by the platform out of its commission.
"""
from decimal import ROUND_HALF_UP, Decimal

from core.models import SiteSettings


def _round(value):
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def split(price_cents, commission_pct):
    """(commission_cents, mentor_earnings_cents) for a price at a commission percentage."""
    if price_cents <= 0:
        raise ValueError("Price must be positive")
    commission = _round(Decimal(price_cents) * Decimal(commission_pct) / 100)
    return commission, price_cents - commission


def processing_fee(price_cents, site=None):
    site = site or SiteSettings.get()
    return _round(Decimal(price_cents) * Decimal(site.processing_fee_pct) / 100) + site.processing_fee_fixed_cents


def quote(package, site=None):
    site = site or SiteSettings.get()
    pct = Decimal(site.mentor_commission_pct)
    commission, earnings = split(package.price_cents, pct)
    return {
        "price_cents": package.price_cents,
        "commission_pct": pct,
        "commission_cents": commission,
        "mentor_earnings_cents": earnings,
        "processing_fee_cents": processing_fee(package.price_cents, site),
    }


def refund_split(booking, amount):
    """Split a refund between the mentor's earnings and the platform's commission in proportion to the original split."""
    remaining = booking.price_cents - booking.refunded_cents
    if amount <= 0 or amount > remaining:
        raise ValueError("Refund amount out of range")
    mentor_left = booking.mentor_earnings_cents - booking.mentor_refunded_cents
    commission_left = booking.commission_cents - booking.commission_refunded_cents
    if amount == remaining:
        return mentor_left, commission_left
    mentor_part = min(_round(Decimal(amount) * booking.mentor_earnings_cents / booking.price_cents), mentor_left)
    commission_part = amount - mentor_part
    if commission_part > commission_left:
        commission_part = commission_left
        mentor_part = amount - commission_part
    return mentor_part, commission_part


def dollars(cents):
    return f"${cents / 100:,.2f}"
