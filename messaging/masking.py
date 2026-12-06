"""F-16: phone numbers, emails and payment handles are masked until the first booking is confirmed."""
import re

EMAIL = re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+(?:\s*(?:\.|\(dot\)|\[dot\])\s*[\w-]+)+", re.I)
PHONE = re.compile(r"(?:\+?1[\s.\-]?)?\(?\b\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}\b")
PAY_LINK = re.compile(r"(?:https?://)?(?:www\.)?(?:venmo\.com|paypal\.(?:me|com)|cash\.app|zellepay\.com)\S*", re.I)
PAY_WORD = re.compile(r"\b(?:venmo|paypal|cash\s?app|zelle)\b|(?<![\w$])\$[A-Za-z][\w-]{2,}|@[A-Za-z][\w-]{3,}(?=\s|$)", re.I)

OFF_PLATFORM = re.compile(
    r"\b(?:pay|paying|payment|send)\b[^.?!\n]{0,30}\b(?:directly|in cash|cash|outside|off[- ]?(?:the )?(?:app|platform|site))\b"
    r"|\b(?:off|outside)(?: of)? (?:the )?(?:app|platform|site|connectmycoach)\b", re.I)

REMINDER = "Contact details and payment links are hidden until your first booking is confirmed. Paying outside ConnectMyCoach breaks our Terms and removes your protection."


def mask(text):
    """Return (masked_text, was_masked)."""
    out = text
    for pattern, label in ((PAY_LINK, "[payment link hidden]"), (EMAIL, "[email hidden]"), (PHONE, "[phone hidden]"), (PAY_WORD, "[payment app hidden]")):
        out = pattern.sub(label, out)
    return out, out != text


def flags(text):
    """F-32: why a message needs an owner's look, at any point in the relationship (empty list = nothing)."""
    out = []
    if PAY_LINK.search(text) or re.search(r"\b(?:venmo|cash\s?app|zelle|paypal)\b|(?<![\w$])\$[A-Za-z][\w-]{2,}", text, re.I):
        out.append("payment app")
    if PHONE.search(text):
        out.append("phone number")
    if OFF_PLATFORM.search(text):
        out.append("off-platform arrangement")
    return out
