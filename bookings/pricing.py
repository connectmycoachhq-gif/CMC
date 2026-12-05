"""Platform fee maths (F-07). The owner picks the fee % and who pays it in Settings."""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from core.models import SiteSettings


@dataclass
class Quote:
    price_cents: int  # coach's price
    fee_cents: int  # platform fee
    family_cents: int  # what the family pays
    coach_cents: int  # what the coach receives


def quote(price_cents, site=None):
    site = site or SiteSettings.get()
    fee = int((Decimal(price_cents) * Decimal(site.platform_fee_pct) / 100).quantize(Decimal("1"), ROUND_HALF_UP))
    if site.fee_mode == SiteSettings.FeeMode.FROM_COACH:
        return Quote(price_cents, fee, price_cents, price_cents - fee)
    if site.fee_mode == SiteSettings.FeeMode.SPLIT:
        coach_part = fee // 2
        return Quote(price_cents, fee, price_cents + (fee - coach_part), price_cents - coach_part)
    return Quote(price_cents, fee, price_cents + fee, price_cents)
