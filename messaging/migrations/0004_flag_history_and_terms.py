"""Dec 6 (F-23, F-32): flag existing messages, and add the on-platform payment clauses to the coach and mentor
agreements and the family Terms. Raising the version asks everyone to accept the new text at their next visit."""
import re

from django.db import migrations

PLAYER_CLAUSE = (
    "\n\nPAYMENTS ON THE PLATFORM (added Dec 6; PLACEHOLDER: counsel to finalize before launch)\n\n"
    "1. Every payment for sessions, calls, film reviews or packages with a family you met through ConnectMyCoach must be made "
    "through ConnectMyCoach. You will not ask for or accept cash, Venmo, Cash App, Zelle, PayPal or any other payment outside "
    "the platform from those families.\n\n"
    "2. ConnectMyCoach may remove your account if you arrange or accept payment outside the platform. Messages that mention "
    "payment apps, phone numbers or paying outside the platform are flagged for review.\n\n"
    "3. Buyout: if you want to work with a family you met through ConnectMyCoach outside the platform, you may do so only after "
    "paying ConnectMyCoach a buyout fee of [AMOUNT TO BE SET BY COUNSEL] per family.\n\n"
    "4. [No non-solicitation clause is included. Counsel to advise whether one may be added.]"
)
FAMILY_CLAUSE = (
    "\n\nPAYMENTS ON THE PLATFORM (added Dec 6; PLACEHOLDER: counsel to finalize before launch)\n\n"
    "1. You agree to pay for every session, call, film review or package with a coach or mentor you found on ConnectMyCoach "
    "through ConnectMyCoach, and not by cash, Venmo, Cash App, Zelle, PayPal or any other way outside the platform. Payments "
    "outside the platform aren't covered by our refund, cancellation or safety protections.\n\n"
    "2. ConnectMyCoach may remove your account if you arrange or make payment outside the platform. Contact details are hidden "
    "in messages until your first booking, and messages that mention payment apps, phone numbers or paying outside the platform "
    "are flagged for review.\n\n"
    "3. Buyout: if you want to work with a coach or mentor you met through ConnectMyCoach outside the platform, you may do so "
    "only after paying ConnectMyCoach a buyout fee of [AMOUNT TO BE SET BY COUNSEL].\n\n"
    "4. [No non-solicitation clause is included. Counsel to advise whether one may be added.]"
)
MARK = "PAYMENTS ON THE PLATFORM"

PAY = re.compile(r"(?:venmo\.com|paypal\.(?:me|com)|cash\.app|zellepay\.com)|\b(?:venmo|cash\s?app|zelle|paypal)\b|(?<![\w$])\$[A-Za-z][\w-]{2,}", re.I)
PHONE = re.compile(r"(?:\+?1[\s.\-]?)?\(?\b\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}\b")
OFF = re.compile(r"\b(?:pay|paying|payment|send)\b[^.?!\n]{0,30}\b(?:directly|in cash|cash|outside|off[- ]?(?:the )?(?:app|platform|site))\b"
                 r"|\b(?:off|outside)(?: of)? (?:the )?(?:app|platform|site|connectmycoach)\b", re.I)


def forward(apps, schema_editor):
    LegalDocument = apps.get_model("core", "LegalDocument")
    for slug, clause in (("coach-agreement", PLAYER_CLAUSE), ("mentor-agreement", PLAYER_CLAUSE), ("terms", FAMILY_CLAUSE)):
        doc = LegalDocument.objects.filter(slug=slug).first()
        if doc and MARK not in doc.body:
            doc.body = doc.body.rstrip() + clause
            doc.version += 1
            doc.save()
    Message = apps.get_model("messaging", "Message")
    for m in Message.objects.filter(review=""):
        reasons = [r for r, p in (("payment app", PAY), ("phone number", PHONE), ("off-platform arrangement", OFF)) if p.search(m.body)]
        if reasons:
            m.flag_reasons, m.review = ", ".join(reasons), "open"
            m.save(update_fields=["flag_reasons", "review"])


class Migration(migrations.Migration):
    dependencies = [
        ("messaging", "0003_message_flags"),
        ("core", "0004_dec6_settings"),
    ]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
