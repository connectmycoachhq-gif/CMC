"""NIL tracking (F-31, absorbs F-25).

Every payment and refund is already in the shared ledger (`bookings.PaymentTransaction`), tagged with the
player whose Stripe account it moved on and the family who paid. From that:
  - the running total per family-to-player pair, across training and mentorship
  - a flag for the player and the owner when a pair reaches the threshold ($600): the NIL Go report is
    due within 5 business days
  - a flag on purchase for any single package at or above the threshold
Totals use what the family paid (gross, less refunds), the conservative reading of the threshold.
"""
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from bookings.models import PaymentTransaction
from core.models import SiteSettings
from core.notify import notify, notify_owners, url

from .models import AthleteRecord, NILFlag, add_business_days

TX = PaymentTransaction.Kind


def _gross(qs):
    agg = qs.aggregate(paid=Sum("amount_cents", filter=Q(kind=TX.CHARGE)), back=Sum("amount_cents", filter=Q(kind=TX.REFUND)))
    return (agg["paid"] or 0) - (agg["back"] or 0)


def pair_total(athlete, family):
    return _gross(PaymentTransaction.objects.filter(athlete=athlete, family=family))


def totals_for(athlete):
    """[(family, total_cents, flag or None)] for one player, largest first."""
    from accounts.models import FamilyProfile

    rows = (PaymentTransaction.objects.filter(athlete=athlete, family__isnull=False, kind__in=[TX.CHARGE, TX.REFUND])
            .values("family").annotate(paid=Sum("amount_cents", filter=Q(kind=TX.CHARGE)),
                                       back=Sum("amount_cents", filter=Q(kind=TX.REFUND))))
    fams = FamilyProfile.objects.in_bulk([r["family"] for r in rows])
    flags = {f.family_id: f for f in athlete.nil_flags.filter(reason=NILFlag.Reason.RUNNING_TOTAL)}
    out = [(fams[r["family"]], (r["paid"] or 0) - (r["back"] or 0), flags.get(r["family"])) for r in rows]
    return sorted(out, key=lambda t: -t[1])


def _raise(athlete, family, reason, total, source):
    site = SiteSettings.get()
    flag = NILFlag.objects.create(
        athlete=athlete, family=family, reason=reason, total_cents=total, threshold_cents=site.nil_threshold_cents,
        source=source[:120], due_on=add_business_days(timezone.localdate(), site.nil_report_business_days),
    )
    what = (f"payments from the {family.user.last_name or family.user.public_name} family reached ${total / 100:,.2f}"
            if reason == NILFlag.Reason.RUNNING_TOTAL else f"a single package of ${total / 100:,.2f} was bought")
    due = flag.due_on.strftime("%A, %B %-d")

    def tell():
        notify(athlete.user, "nil_flag", "NIL report due: please report to NIL Go",
               f"Your {what} ({source}). This is at or above the ${site.nil_threshold_cents / 100:,.0f} NIL reporting threshold, "
               f"so it must be reported to NIL Go by {due} (within {site.nil_report_business_days} business days).\n\n"
               f"Your disclosure document and payment history: {url('/athlete/nil/')}")
        notify_owners("nil_flag", f"NIL report due by {due}: {athlete}",
                      f"{athlete}: {what} ({source}). NIL Go report due by {due}.\n\n{url('/owner/nil/')}")
    transaction.on_commit(tell)
    return flag


def check_payment(athlete_id, family_id, amount_cents, source, single_package=False):
    """Call after every successful charge. Raises the flags that are now due (once per pair for the running total)."""
    from accounts.models import FamilyProfile

    site = SiteSettings.get()
    threshold = site.nil_threshold_cents
    if not threshold:
        return []
    athlete = AthleteRecord.objects.get(pk=athlete_id)
    family = FamilyProfile.objects.select_related("user").get(pk=family_id)
    raised = []
    if single_package and amount_cents >= threshold:
        raised.append(_raise(athlete, family, NILFlag.Reason.SINGLE_PACKAGE, amount_cents, source))
    total = pair_total(athlete, family)
    if total >= threshold and not NILFlag.objects.filter(athlete=athlete, family=family, reason=NILFlag.Reason.RUNNING_TOTAL).exists():
        raised.append(_raise(athlete, family, NILFlag.Reason.RUNNING_TOTAL, total, source))
    return raised


def after_charge(athlete, family, amount_cents, source, single_package=False):
    """Schedule the NIL check for after the payment's transaction commits."""
    if athlete is None or family is None:
        return
    a, f = athlete.pk, family.pk
    transaction.on_commit(lambda: check_payment(a, f, amount_cents, source, single_package))


def ledger_rows(athlete):
    """Every money movement on the player's account, oldest first, for statements and exports."""
    return (PaymentTransaction.objects.filter(athlete=athlete)
            .select_related("family__user", "booking", "package", "mentorship_booking", "booking__player", "mentorship_booking__player")
            .order_by("created_at"))


def backfill(notify_now=False):
    """Raise any running-total flags the ledger already justifies, dated when the total crossed the threshold.

    For payment history recorded before NIL tracking (or imported data). Doesn't send notifications unless
    asked. Returns the flags created.
    """
    from accounts.models import FamilyProfile

    site = SiteSettings.get()
    threshold = site.nil_threshold_cents
    if not threshold:
        return []
    made = []
    rows = (PaymentTransaction.objects.filter(athlete__isnull=False, family__isnull=False, kind__in=[TX.CHARGE, TX.REFUND])
            .order_by("created_at", "id").values("athlete_id", "family_id", "kind", "amount_cents", "created_at", "note"))
    totals, crossed = {}, {}
    for r in rows:
        key = (r["athlete_id"], r["family_id"])
        totals[key] = totals.get(key, 0) + (r["amount_cents"] if r["kind"] == TX.CHARGE else -r["amount_cents"])
        if key not in crossed and totals[key] >= threshold:
            crossed[key] = r
    for (athlete_id, family_id), r in crossed.items():
        if NILFlag.objects.filter(athlete_id=athlete_id, family_id=family_id, reason=NILFlag.Reason.RUNNING_TOTAL).exists():
            continue
        if notify_now:
            made.append(_raise(AthleteRecord.objects.get(pk=athlete_id), FamilyProfile.objects.get(pk=family_id),
                               NILFlag.Reason.RUNNING_TOTAL, pair_total(athlete_id, family_id), r["note"] or "payment history"))
            continue
        on = timezone.localtime(r["created_at"]).date()
        made.append(NILFlag.objects.create(
            athlete_id=athlete_id, family_id=family_id, reason=NILFlag.Reason.RUNNING_TOTAL, total_cents=pair_total(athlete_id, family_id),
            threshold_cents=threshold, source=(r["note"] or "payment history")[:120], triggered_at=r["created_at"],
            due_on=add_business_days(on, site.nil_report_business_days)))
    return made
