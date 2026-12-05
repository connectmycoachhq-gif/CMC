"""F-16: phone numbers, emails and payment handles are masked until the first booking is confirmed."""
import re

EMAIL = re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+(?:\s*(?:\.|\(dot\)|\[dot\])\s*[\w-]+)+", re.I)
PHONE = re.compile(r"(?:\+?1[\s.\-]?)?\(?\b\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}\b")
PAY_LINK = re.compile(r"(?:https?://)?(?:www\.)?(?:venmo\.com|paypal\.(?:me|com)|cash\.app|zellepay\.com)\S*", re.I)
PAY_WORD = re.compile(r"\b(?:venmo|paypal|cash\s?app|zelle)\b|(?<![\w$])\$[A-Za-z][\w-]{2,}|@[A-Za-z][\w-]{3,}(?=\s|$)", re.I)

REMINDER = "Contact details and payment links are hidden until your first booking is confirmed. Paying outside ConnectMyCoach breaks our Terms and removes your protection."


def mask(text):
    """Return (masked_text, was_masked)."""
    out = text
    for pattern, label in ((PAY_LINK, "[payment link hidden]"), (EMAIL, "[email hidden]"), (PHONE, "[phone hidden]"), (PAY_WORD, "[payment app hidden]")):
        out = pattern.sub(label, out)
    return out, out != text
